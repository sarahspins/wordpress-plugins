<?php
if (!defined('ABSPATH')) exit;

final class IFPROG_Auto_Import {
    const HOOK = 'ifprog_discover_new_seasons';
    const LOCK = 'ifprog_discovery_running';
    const STATE = 'ifprog_discovery_review_v194';
    const PROGRAMS = [1 => 'Learn to Skate', 8 => 'Learn to Play'];

    public static function init() {
        add_action('init', [__CLASS__, 'schedule']);
        add_action(self::HOOK, [__CLASS__, 'run']);
    }

    public static function clear() {
        wp_clear_scheduled_hook(self::HOOK);
    }

    private static function enabled($settings) {
        return !empty($settings['auto_discover']) && $settings['status'] === 'ready'
            && is_email($settings['notification_email']);
    }

    public static function schedule() {
        $s = IFPROG_Monitoring::settings();
        $event = wp_get_scheduled_event(self::HOOK);
        $frequency = ['twice_daily'=>'twicedaily', 'weekly'=>'weekly', 'daily'=>'daily'][$s['interval']] ?? 'daily';
        if ($event && (!self::enabled($s) || $event->schedule !== $frequency)) {
            self::clear();
            $event = false;
        }
        if (!$event && self::enabled($s)) wp_schedule_event(time() + 300, $frequency, self::HOOK);
    }

    private static function id($value) {
        if (!is_int($value) && !is_string($value)) return 0;
        return filter_var($value, FILTER_VALIDATE_INT, ['options'=>['min_range'=>1]]) ?: 0;
    }

    private static function day($raw) {
        if (!is_string($raw) || !preg_match('/^(\d{4})-(\d\d)-(\d\d)(?:[T ]\d\d:\d\d.*)?$/D', $raw, $m)) return '';
        return checkdate($m[2], $m[3], $m[1]) ? substr($raw, 0, 10) : '';
    }

    // Require a known program AND a standard name. Unexpected suffixes stay in review.
    private static function review_reason($p, $a, $s) {
        $name = sanitize_text_field($a['name'] ?? '');
        if (preg_match('/special|drop[ -]?in/i', $name)) return 'Specialty or drop-in season';
        $start = self::day($a['start_date'] ?? '');
        $end = self::day($a['end_date'] ?? '');
        if (!$start || !$end || $start > $end || strtotime($end) - strtotime($start) > 366 * DAY_IN_SECONDS) return 'Check season dates';
        if (in_array(strtolower((string) ($a['status'] ?? '')), ['cancelled','canceled','inactive','archived'], true)
            || !empty($a['inactive']) || !empty($a['is_production'])) return 'Inactive or production season';
        $label = $p === 1 ? 'skate' : 'play(?: hockey)?';
        $month = '(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|fall|spring|winter|summer)';
        $name = trim(preg_replace('/[\s–—-]+/u', ' ', $name));
        if (!preg_match('/^(?:(?:' . $month . '|20\d\d) )*learn to ' . $label . '(?: (?:' . $month . '|20\d\d))*$/iD', $name)) return 'Unrecognized season name';
        if (empty($s[$p === 1 ? 'draft_skate' : 'draft_play'])) return 'Review-only program';
        return '';
    }

    private static function select_rows($preview) {
        $teams = $levels = $held = [];
        $keys = [];
        foreach ($preview['rows'] as $r) {
            $key = ($r['row_type'] ?? 'team') === 'level' ? 'l' . ($r['league_id'] ?? '') : 't' . ($r['team_id'] ?? '');
            if (isset($keys[$key])) return [[], [], ['Duplicate source IDs']];
            $keys[$key] = true;
            if (empty($r['eligible'])) continue;
            $league = self::id($r['league_id'] ?? null);
            $level = ($r['row_type'] ?? 'team') === 'level';
            $team = self::id($r['team_id'] ?? null);
            $why = '';
            if (!$league || (!$level && !$team) || self::id($r['facility_id'] ?? null) !== 1) $why = 'identity or facility';
            elseif (isset($r['source_payload']['league']['season_id']) && (int)$r['source_payload']['league']['season_id'] !== $preview['season_id']) $why = 'other season';
            elseif ($league === IFPROG_Sync::CURRENT_LEARN_TO_PLAY_LEAGUE_ID) $why = 'League 86 routing';
            elseif (!empty($r['existing_level_id']) || !empty($r['existing_id']) || (!$level && IFPROG_Sync::find_program($team))) $why = 'existing record';
            elseif (strtolower($r['format'] ?? '') !== 'class' || preg_match('/specialty|drop[ -]?in/i', ($r['title'] ?? '') . ' ' . ($r['level'] ?? ''))) $why = 'specialty or non-class';
            elseif (empty($r['sport']['slug'])) $why = 'sport mapping';
            if ($why) {
                $held[] = ($level ? 'Level ' . $league : 'Team ' . $team) . ' (' . $why . ')';
            } elseif ($level) {
                $levels[] = $league;
            } else {
                $teams[] = $team;
            }
        }
        return [$teams,$levels,$held];
    }

    private static function scan($s, $commit = false, &$state = []) {
        if (!IFPROG_Dash::ready() || IFPROG_Dash::company_slug() !== 'iceandfield') {
            throw new RuntimeException('Check the iceandfield DASH connection.');
        }
        $list = IFPROG_Dash::seasons(['force'=>true, 'cache_ttl'=>300]);
        if (is_wp_error($list) || empty($list['data']) || !is_array($list['data'])) throw new RuntimeException('DASH seasons unavailable.');
        $excluded = IFPROG_Discovery::excluded();
        $today = current_datetime()->format('Y-m-d');
        $items = [];
        $seen = [];
        foreach ($list['data'] as $r) {
            $id = self::id($r['id'] ?? null);
            if (!$id || isset($seen[$id])) throw new RuntimeException('Invalid or duplicate DASH season IDs.');
            $seen[$id] = true;
        }
        $expanded = 0;
        if ($commit) set_transient(IFPROG_Preview::SEASONS_TRANSIENT, $list['data'], 15 * MINUTE_IN_SECONDS);
        foreach ($list['data'] as $r) {
            $a = $r['attributes'] ?? [];
            $p = self::id($a['program_id'] ?? null);
            if (!isset(self::PROGRAMS[$p]) || self::id($a['facility_id'] ?? null) !== 1) continue;
            $id = (int) $r['id'];
            $end = self::day($a['end_date'] ?? '');
            if ($end && $end < $today) continue;
            $name = sanitize_text_field($a['name'] ?? '') ?: 'Season #' . $id;
            $item = ['id'=>$id, 'program'=>$p, 'name'=>$name, 'post'=>0, 'action'=>'Review', 'note'=>''];
            if (isset($excluded[$id]) || IFPROG_Sync::find_season($id)) {
                $item['action'] = 'Skip';
                $item['note'] = isset($excluded[$id]) ? 'Never Import' : 'Already in WordPress';
            } elseif ($reason = self::review_reason($p, $a, $s)) {
                $item['note'] = $reason;
            } elseif (++$expanded > 4) {
                $item['note'] = 'Batch limit reached. Review manually.';
            } else {
                $item = self::evaluate_season($item, $r, $commit, $state);
            }
            if ($commit && $item['action'] !== 'Skip') {
                self::queue($state, $item);
                update_option(self::STATE, $state, false);
            }
            $items[$id] = $item;
        }
        return $items;
    }

    private static function evaluate_season($item, $record, $commit, &$state) {
        $id = $item['id'];
        $preview = IFPROG_Preview::build($record, true, false);
        if (is_wp_error($preview) || ($preview['season_id'] ?? 0) !== $id || !empty($preview['existing_season_id'])) {
            $item['note'] = 'Check DASH preview or existing record';
            return $item;
        }
        list($teams,$levels,$held) = self::select_rows($preview);
        $item['note'] = count($teams) . ' classes, ' . count($levels) . ' standalone levels';
        if ($held) $item['note'] .= '. Held for review: ' . implode(', ', $held);
        if (!$teams && !$levels) {
            $item['note'] .= '. No eligible rows yet.';
            return $item;
        }
        if (!$commit) {
            $item['action'] = 'Would create drafts';
            return $item;
        }
        $latest = IFPROG_Monitoring::settings();
        if (isset(IFPROG_Discovery::excluded()[$id]) || !self::enabled($latest) ||
            self::review_reason($item['program'], $record['attributes'], $latest) || IFPROG_Sync::find_season($id)) {
            $item['action'] = 'Skip';
            return $item;
        }
        // Save a recovery notice before the first write. A timeout may leave a partial draft.
        $recovery = $item;
        $recovery['note'] = 'Import interrupted. Check the season and its child drafts before continuing.';
        $recovery['interrupted'] = true;
        self::queue($state, $recovery);
        update_option(self::STATE, $state, false);
        $slug = $item['program'] === 1 ? 'learn-to-skate' : 'learn-to-play';
        $categories = IFPROG_Post_Types::assignment_term_ids('ifprog_category', [$slug]);
        $result = IFPROG_Sync::run($preview, $teams, false, false, $levels, [], [], ['category'=>$categories], true, true);
        if (is_wp_error($result)) {
            $item['note'] = 'Draft import failed. Check Season Discovery.';
        } else {
            $item['post'] = (int) $result['season_id'];
            $item['action'] = !empty($result['errors']) ? 'Partial draft' : ($held ? 'Draft with held rows' : 'Draft ready');
            $item['note'] = sprintf('%d levels and %d classes created.', $result['levels_created'], $result['created']);
            if ($held) $item['note'] .= ' Held for review: ' . implode(', ', $held);
            if ($result['errors']) $item['note'] .= ' Check Activity Log for warnings.';
        }
        return $item;
    }

    private static function url($item) {
        return admin_url($item['post'] ? 'post.php?post=' . absint($item['post']) . '&action=edit'
            : 'admin.php?page=ifprog-preview&ifprog_view=all#ifprog-dash-season-' . absint($item['id']));
    }

    private static function notify(&$state, $email) {
        if (empty($state['pending'])) return;
        $lines = ['Ice & Field Programming', 'Review these DASH seasons in WordPress. Nothing was published.', ''];
        foreach ($state['pending'] as $item) {
            $lines[] = $item['action'] . ' — ' . $item['name'] . ' (#' . $item['id'] . ')';
            $lines[] = $item['note'];
            $lines[] = self::url($item);
            if ($item['post']) {
                $discovery = $item;
                $discovery['post'] = 0;
                $lines[] = 'Check DASH rows: ' . self::url($discovery);
            }
            $lines[] = '';
        }
        $lines[] = 'Review classifications, dates and individual Level and class drafts before publishing.';
        $lines[] = admin_url('admin.php?page=ifprog-monitoring');
        $subject = '[Ice & Field] Programming review (' . count($state['pending']) . ')';
        $body = implode("\n", $lines);
        $ok = is_callable(['IFDC_Mailer','send'])
            ? IFDC_Mailer::send('ifprog_discovery', [$email], $subject, $body)
            : wp_mail($email, $subject, $body);
        if ($ok) {
            foreach ($state['pending'] as $id => $item) $state['sent'][$id] = $item['key'];
            $state['pending'] = [];
        }
        $state['mail'] = ($ok ? 'Accepted by mail transport' : 'Rejected. Will retry') . ' · ' . current_time('mysql');
        update_option(self::STATE, $state, false);
        IFPROG_Audit::record('review_digest', $state['mail'], ['source'=>'monitoring','severity'=>$ok?'success':'error']);
    }

    private static function queue(&$state, $item) {
        $id = $item['id'];
        $item['key'] = hash('sha256', $item['name'] . '|' . $item['action'] . '|' . $item['post'] . '|' . $item['note']);
        if (($state['sent'][$id] ?? '') !== $item['key']) $state['pending'][$id] = $item;
        else unset($state['pending'][$id]);
    }

    public static function run() {
        $s = IFPROG_Monitoring::settings();
        if (!self::enabled($s) || get_transient(IFPROG_Monitoring::AUTOMATIC_SYNC_LOCK)) return;
        $now = time();
        $old = (int) get_option(self::LOCK, 0);
        if ($old && $old < $now - HOUR_IN_SECONDS) delete_option(self::LOCK);
        if (!add_option(self::LOCK, $now, '', false)) return;
        $state = (array) get_option(self::STATE, []);
        try {
            $items = self::scan($s, true, $state);
            $state['last'] = current_time('mysql');
            $state['items'] = $items;
            $state['sent'] = array_intersect_key($state['sent'] ?? [], $items);
            unset($state['error']);
            foreach ($items as $id => $item) {
                if ($item['action'] === 'Skip') {
                    if ($item['note'] === 'Never Import' || (empty($state['pending'][$id]['post']) && empty($state['pending'][$id]['interrupted']))) unset($state['pending'][$id]);
                    continue;
                }
                IFPROG_Audit::record('auto_discovery', $item['action'] . ' — ' . $item['name'] . '. ' . $item['note'],
                    ['source'=>'monitoring','dash_season_id'=>$id,'season_id'=>$item['post']]);
            }
            foreach (($state['pending'] ?? []) as $id => $pending) {
                if ($pending['post'] && get_post_status($pending['post']) !== 'draft') unset($state['pending'][$id]);
                if (!$pending['post'] && !isset($items[$id])) unset($state['pending'][$id]);
            }
            update_option(self::STATE, $state, false);
            self::notify($state, $s['notification_email']);
        } catch (Throwable $e) {
            $state = (array) get_option(self::STATE, []);
            $state['error'] = 'Check DASH connection, seasons and mail status. Last attempt: ' . current_time('mysql');
            update_option(self::STATE, $state, false);
            IFPROG_Audit::record('discovery_failed', $state['error'], ['source'=>'monitoring','severity'=>'error']);
        } finally {
            if ((int) get_option(self::LOCK) === $now) delete_option(self::LOCK);
        }
    }

    public static function controls($s) {
        $labels = ['auto_discover'=>'Enable automatic discovery and review emails',
            'draft_skate'=>'Create drafts for standard Learn to Skate seasons (DASH program 1)',
            'draft_play'=>'Create drafts for standard Learn to Play seasons (DASH program 8)'];
        foreach ($labels as $key=>$label) {
            echo '<p><label><input type="checkbox" name="' . esc_attr(IFPROG_Monitoring::OPTION . '[' . $key . ']') . '" value="1" '
                . checked(!empty($s[$key]), true, false) . '> ' . esc_html($label) . '</label></p>';
        }
        echo '<p>Only iceandfield facility 1. Unchecked programs, specialty seasons and ambiguous matches go to review only. Existing records are skipped. Drafts require manual approval. No automatic publishing.</p>';
    }

    public static function panel($s) {
        if (!current_user_can('manage_options')) return;
        $state = (array) get_option(self::STATE, []);
        $items = $state['items'] ?? [];
        $next = wp_next_scheduled(self::HOOK);
        echo '<section class="ifprog-card"><h2>Automatic season discovery</h2><p>';
        echo esc_html(!self::enabled($s) ? 'Off' : ($next ? 'Next scheduled check: ' . wp_date('M j, Y g:i a T', $next) : 'Waiting for WP-Cron scheduling'));
        echo ' · Last successful check: ' . esc_html($state['last'] ?? 'None') . '</p>';
        if (!empty($state['error'])) echo '<p role="alert">' . esc_html($state['error']) . '</p>';
        if (!empty($state['pending'])) echo '<p>Pending email items: ' . count($state['pending']) . '</p>';
        if (!empty($state['mail'])) echo '<p>Review email: ' . esc_html($state['mail']) . '</p>';
        echo '<p>Preview uses saved draft settings even while paused. Save any changes below first. No imports or email during preview.</p><form method="post">';
        wp_nonce_field('ifprog_preview_auto', 'ifprog_preview_token');
        echo '<button class="button button-secondary" name="ifprog_preview_only" value="1">Preview Automatic Imports</button></form>';
        if (isset($_POST['ifprog_preview_only'])) {
            check_admin_referer('ifprog_preview_auto', 'ifprog_preview_token');
            echo '<h3>Preview only</h3>';
            try {
                $items = self::scan($s);
                if (!$items) echo '<p>No current or future matching seasons.</p>';
            } catch (Throwable $e) {
                $items = [];
                echo '<p role="alert">Preview unavailable. Check the DASH connection and season records.</p>';
            }
        } elseif ($items) echo '<h3>Last scheduled results</h3>';
        if ($items) {
            echo '<table class="widefat striped"><thead><tr><th>Season</th><th>Program</th><th>Decision</th><th>Details</th></tr></thead><tbody>';
            foreach ($items as $item) {
                echo '<tr><td><a href="' . esc_url(self::url($item)) . '">' . esc_html($item['name'] . ' #' . $item['id']) . '</a></td><td>'
                    . esc_html(self::PROGRAMS[$item['program']]) . '</td><td>' . esc_html($item['action']) . '</td><td>' . esc_html($item['note']) . '</td></tr>';
            }
            echo '</tbody></table>';
        }
        echo '</section>';
    }
}
