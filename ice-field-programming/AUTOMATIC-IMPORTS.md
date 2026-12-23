# Ice & Field Programming 1.9.4

### Before enabling discovery

1. Back up WordPress and test the replacement ZIP on staging. Leave the shared Dash Connector active. Installation leaves new discovery disabled. Existing opt-in season refreshes and cleanup keep their own settings.
2. In Programming → Monitoring, leave automatic discovery unchecked and click **Preview Automatic Imports**. The preview reads DASH and may populate connector caches. It creates no posts or terms, sends no mail and leaves the review queue unchanged. It uses saved settings. Save any draft preference changes while still paused before previewing.
3. Check the notification address. The default is the saved monitoring address or WordPress administrator address. Choose a mailbox whose readers have access to the WordPress admin review screens. Confirm delivery using a staging mail capture service.
4. To activate, choose Ready, check **Enable automatic discovery and review emails**, choose the frequency, and save. Both draft checkboxes default on. Clearing either makes that program review-only. Pausing or disabling stops this job, including retries. WP-Cron targets the first check about five minutes after scheduling and needs a working cron runner or site traffic. No immediate import button is provided.

### What the job does

The company must be iceandfield and the facility must be 1. DASH program 1 covers Learn to Skate including specialty seasons. Program 8 covers Learn to Play. Season IDs 56 and 57 are examples, not permanent selectors.

The job skips ended, excluded and already linked seasons including drafts and trash. It inspects up to four new standard seasons per check. Extras are flagged for manual review. Specialty, drop-in, unfamiliar and ambiguous names require review. Standard names can include month, year or season words before or after the program name. The selection uses parent IDs and the name guard independently of the older family-label controls.

Eligible classes and standalone levels become drafts under a draft season. Existing teams, non-class rows, unmapped sports and League 86 remain for manual review. Ineligible rows are not selected. An empty season is checked again until it has eligible rows. Once linked, use Season Discovery for later additions or incomplete imports. Approval of a season does not approve its children. Review sport, group, category, schedules, prices and registration links before publishing. New drafts have automatic refresh and publication turned off.

### Email and recovery

A single digest groups new or changed review items. Links lead to WordPress drafts or the highlighted Season Discovery row. No daily reminder is sent for unchanged items. The connector mailer records attempts in Email History when available. Other installations use wp_mail. Transport acceptance cannot guarantee delivery. Rejected submissions retry on the next successful check. Monitoring shows the last check, pending email count and last mail status. Check Activity Log for warnings. Failed connector checks are logged separately.

A partial import can leave drafts. A recovery notice is queued before writing. Review partial records manually instead of deleting and reimporting. A stale job lock expires after an hour. Avoid concurrent manual imports of the same season. Long seasons may approach the server's request timeout.

### Validation

The separate CLI test harness uses synthetic DASH responses and in-memory substitutes for WordPress and email. Run php test.php next to the extracted plugin folder. Optionally pass the local connector class-ifdc-mailer.php path to exercise that mail wrapper. Never place the test file inside the plugin or public web root. The live site, cron runner and mailbox were not tested. Roll back with the prior plugin ZIP after disabling discovery. Code rollback does not remove imported records.
