# Ice & Field Display Controller

### Phone content pilot

The phone web app uses the same playlist as the desktop controller. On Display 01,
create `mobile-access.json` in the controller state directory with an `origin`
of `https://<controller-magicdns-name>:8443` and an `editors` array of permitted
Tailscale sign-in emails. Restart the controller user service, then configure
`sudo tailscale serve --bg --yes --https=8443 http://127.0.0.1:8789`.
Open the HTTPS address while connected to Tailscale and add it to the home
screen in Safari on iPhone or Chrome on Android.

Add trusted operator emails to the `administrators` array to enable **Screen
controls** in the app. It opens the full controller, including all content
channels, screen assignments, timed takeovers, and fleet settings. The TV
power picker sends each command to the selected node via Display 01. Playback
nodes also need the updated controller to accept those commands from the master.

Before inviting staff, restrict their tailnet grant to TCP 8443 on the
controller. Keep the existing desktop controller port and SSH restricted to
administrators. Test tagged playback-node access on Display 03 before changing
the rest of the fleet.

In the Local Media Library, use **Slide title and schedule** to give an image a
friendly title. Slide lists use the filename if the title is blank. Removing
an image also removes it from the node's saved slideshows. An empty slideshow
returns to standby. Direct screen assignments and active or upcoming takeovers
still need to be reassigned before their media can be removed.

**Add to slideshow** appends an image to Video for Screens using its saved dates.
Images already in that playlist show **Currently in slideshow**. On the master,
additions and removals share the same fleet push timer.

On the master, each removal resets a five-minute timer for one fleet push.
**Push updates to playback nodes** sends immediately and clears the timer.
Playback nodes also keep their regular polling schedule. A new playlist saved
in WordPress can replace the master's local Video for Screens edits.

### Automatic TV power

When HDMI-CEC is available, each display Pi keeps itself running and controls only the attached TV. It reads the public weekly schedule cache, wakes the TV 15 minutes before the earliest Gold or Silver rink event, and requests standby 15 minutes after the latest event ends. A valid day with no rink events stays off. If the current weekly cache cannot be read, the safe fallback window is 5:30 AM–11:00 PM.

After waking, the Pi detects its own HDMI-CEC physical address and announces itself as the active source. Each adapter gets two wake and input passes with a power query after each, plus a third pass if the second reports a transmission error or the TV is still waking. Standby can retry once.

LG TVs must have **SIMPLINK (HDMI-CEC)** enabled. The installer enables `ice-field-display-tv-power.service` automatically when `cec-ctl` and `/dev/cec0` are present. Settings can be overridden inside the `tv_power` object in `~/.local/share/ice-field-display-controller/sync.json`.

During scheduled wake hours, the service reissues wake and active-source commands every 15 minutes so TVs can return to the Pi after an input change. The management page's manual standby override suppresses refreshes until the next scheduled transition. Set `input_refresh_seconds` to `0` to disable the refresh. TV power feedback does not confirm the selected input.

### Unattended connectivity recovery

Failed gateway checks log whether the Wi-Fi interface is present, whether IPv4 is assigned, and the number of networks in the cached scan. To opt a node into automatic recovery reboots limited to once per hour, install the current recovery script with `sudo ./install-recovery.sh`, then run `sudo install -d /etc/ice-field-display && sudo touch /etc/ice-field-display/wifi-reboot-enabled`. The reboot requires six consecutive eligible failed checks while Wi-Fi is enabled. The one-hour cooldown persists across reboots and brief reconnections. Tailscale-only outages and an intentionally disabled radio do not trigger it.

Schedule-channel TVs keep a local copy of the public weekly rink calendar. If the live schedule page cannot be reached, the display shows today's saved Gold and Silver schedules side by side with their last-updated time. If today is missing, the TV shows a branded front-desk message. The display checks the live page every 30 seconds and automatically returns to it once it loads. The Pi installer deploys this feature without a WordPress update.

Run `sudo ./install-recovery.sh` once on every display Pi. This enables NetworkManager, SSH, and Tailscale at boot; checks the local gateway and Tailscale every two minutes; restarts only the failed networking layer after two consecutive failures; and repeats recovery without making local playback depend on the network. Tailscale health requires an actual response from another display node rather than trusting its occasionally stale local “Online” status. It does not reboot merely because Wi-Fi or the building internet is unavailable.

The recovery installer also keeps up to 14 days of system logs with a 200 MB cap so the previous boot can be diagnosed. When `/dev/watchdog` is available, systemd's hardware watchdog is enabled to recover a completely frozen board. A reboot after installation is recommended to validate the full boot and watchdog path.

Playback nodes check in with the master after every successful direct synchronization. Fleet Synchronization lists display 01 first as the master, followed by each attached playback node with its saved screen location names, current content assignments, private address, applied content revision, and last-updated time. The device whose management page is open is labeled Current node and highlighted pale yellow. Playback nodes display that same network-wide fleet list by reading it from display 01; if the master cannot be reached, their management page falls back to identifying only the local device as a playback node and shows its last synchronized content revision. Only display 01 renders fleet assignment selectors. It can change any registered screen between Standby, Schedule, Pricing, Public Skating Rules, and Video for Screens over the private Tailscale fleet service; playback nodes accept those commands only from their configured master address. Offline nodes remain visible and report that they could not be reached so the change can be retried when they return. Display 01 also has a Push updates to playback nodes button that requests the normal verified pull immediately over Tailscale; the five-minute poll remains the automatic fallback. Renaming a screen on its local controller is reflected after check-in. A playback node becomes visibly overdue after 15 minutes without a successful direct check-in; cloud-only fallback synchronization does not impersonate a master check-in.

Display 01 also provides screen-specific temporary takeovers for any master or playback screen. Choose one saved image or video, or select multiple images for a custom slideshow, then choose a local start time and duration. The takeover is stored separately from the screen's normal assignment, activates and expires automatically, and restores Schedule, Pricing, Video for Screens, or the prior custom assignment without reconstructing it. Immediate remote takeovers request a normal verified media sync before the command is applied. A scheduled or active takeover is identified in the fleet list and may be cancelled early from the master.

On playback nodes, Local Media Library and Display Content are collapsed by default and labeled as controlled by Display 01. They remain expandable when a local change or troubleshooting step is required. Both sections remain expanded by default on the master.

The management page also provides an attached-TV on/off control for demonstrations and manual use. A manual request remains active until the next scheduled wake or standby transition, when normal schedule control resumes automatically.

Self-contained Raspberry Pi display management for Ice & Field. One physical Pi is a **node** and may drive up to two independently assigned HDMI **screens**. The first Pi can also host the controller.

## Phase 1 capabilities

- Detects connected Wayland/HDMI outputs with `wlr-randr`.
- Assigns a web page, image, video, or standby screen to each output.
- Uses the locally bundled official vector Ice & Field logos, preferring the white SVG on the branded standby screen with a PNG fallback and no website dependency.
- Stores assignments locally and restores them after a reboot.
- Runs one isolated Chromium kiosk instance per connected output.
- Requests 1920×1080 at 30 Hz on Raspberry Pi OS/Wayland before launching Chromium, avoiding unreliable 4K kiosk rendering on large TVs while falling back safely when that exact refresh rate is unavailable.
- Waits for the local Controller, paints a fully local branded startup page, and only then transitions to the assigned display so Chromium never needs to expose a prolonged white loading screen.
- Uses Chromium's local basic password store for kiosk profiles so desktop keyring prompts cannot block unattended startup.
- Provides a local, beginner-friendly control panel.
- Uses the Ice & Field favicon in local and Tailscale management-browser tabs without depending on a hosted asset.
- Provides a local media library for MP4, WebM, PNG, JPEG, WebP, and SVG files, including upload progress, previews, storage reporting, content validation, and safe removal.
- Accepts multiple media files in one selection and uploads them sequentially with combined progress, avoiding a burst of simultaneous transfers on lower-memory nodes.
- Builds locally stored image playlists for named channels with a configurable hold time and a continuous, approximately 0.3-second right-to-left Ice & Field four-color wipe between slides. The image swaps at the exact midpoint without pausing the bands. Band widths and the navy, blue, orange, and gold order vary with every transition.
- Each image's Media Library card contains its optional local start date/time and stop date/time. Blank starts display immediately; blank stops do not expire. Saving a media schedule refreshes every playlist using that image, and screens recalculate eligible slides during playback without requiring a manual refresh.
- Assigns saved media to an individual screen or every connected screen without depending on the WordPress host.
- Uses editable location-based screen names such as **Lobby 1** and **Warm Room 1**, while retaining the HDMI hardware port only as a diagnostic reference.
- Defines reusable **Schedule**, **Pricing**, **Public Skating Rules**, and **Video for Screens** content channels. Each channel may use a web page or locally stored media, and updating it automatically refreshes every screen assigned to that channel.
- Clips browser scrollbars outside the visible edge of full-screen web displays so embedded schedule pages remain clean on TVs.
- Hides the mouse cursor on signage pages by default and treats embedded websites as non-interactive display content.
- Provides a discreet top-right quick-switch menu on every display for Schedule, Pricing, Public Skating Rules, Video for Screens, and the full Controller.
- Opens and navigates the quick-switch menu from common remote-control Menu/Context Menu keys, with Up/Down/Enter/Escape keyboard support and a right-click fallback.
- Keeps controller and node concepts separate so fleet synchronization can be added without changing screen assignments.
- Treats `ice-and-field-display-01` as the master controller and every other fresh installation as a pull-only playback node. Playback nodes check the master immediately at boot and every five minutes, fall back to the WordPress cloud manifest, and otherwise retain their last verified local content.
- Synchronizes shared channels and their media while preserving each node's HDMI assignments and friendly screen names. A fresh unassigned playback node defaults its first display to Video for Screens.
- Exposes the master manifest and checksum-addressed media on read-only port 8788 to localhost and Tailscale's private address range only. Playback nodes do not expose that fleet feed unless explicitly promoted to master and restarted.
- Keeps retired node-only media in a recoverable `sync-retired` folder for 30 days, then deletes it, when the active playback library is aligned to the master.

Remote multi-user access and additional-node enrollment are intentionally deferred until local kiosk behavior has been verified on the Raspberry Pi.

## Install on Raspberry Pi OS Desktop

Copy this directory to the Pi, open a terminal inside it, and run:

```bash
./install.sh
```

The installer uses only software already present in a standard Raspberry Pi OS Desktop installation. Its user services include:

- `ice-field-display-controller.service` — local control panel and display pages
- `ice-field-display-agent.service` — HDMI discovery and Chromium kiosk supervision
- `ice-field-display-sync.service` — controller/cloud content synchronization
- `ice-field-display-tv-power.service` — schedule-driven HDMI-CEC wake and standby when supported

The control panel is available locally at `http://127.0.0.1:8787/`. It is intentionally not exposed to the network until authenticated remote access is implemented.

Fleet settings are available from the control panel under **Fleet synchronization**, or directly at `http://127.0.0.1:8787/sync-settings`. Enter the WordPress username and application password on Display 01 only. The application password is stored locally with owner-only permissions and is never included in a manifest or sent to another node. **Sync now** requests an immediate check without changing the five-minute schedule.

When Ice & Field Display Cloud 0.2.0 or newer is active, Display 01 also polls its authenticated Video for Screens slideshow feed during that five-minute check. A new WordPress slideshow revision is downloaded into Display 01's local media library, converted to the local Ice & Field wipe playlist, and included in the normal master manifest. Playback nodes still pull only from Display 01 or its published recovery manifest; they never need WordPress credentials. If WordPress is unavailable, every display continues using its last verified local slideshow.

Display 01 also publishes a compact read-only fleet snapshot during its five-minute cloud update. WordPress receives only each node's hostname, last check-in time, friendly screen names, and assigned content; remote controls and private credentials remain on the master controller.

The same first-time cloud setup can be completed from Display 01's terminal without exposing the application password on screen:

```bash
python3 ~/.local/lib/ice-field-display-controller/configure_sync.py
```

## Install on an Orange Pi Zero 3 with Armbian XFCE

Use the Ubuntu XFCE image built specifically for **Orange Pi Zero 3**. From this directory run:

```bash
./install-armbian.sh
```

The Armbian installer adds Chromium, X11 display discovery, and the small `xdotool` cursor helper before running the normal user-service installer. It also configures LightDM to sign the current display user into XFCE automatically after reboot; SSH and administrator commands still require the account password. Both services receive the local X11 authorization path so screen discovery and kiosk startup do not depend on manually exporting the desktop environment. The same controller and agent support Armbian/XFCE's `HDMI-1` naming while retaining the Raspberry Pi OS Wayland path. Chromium uses reduced background services suitable for a 1 GB single-screen test node; active content still determines the final memory requirement.

Armbian nodes use a balanced Chromium profile that retains GPU compositing and hardware video decoding but disables Vulkan. The installer protects 1 GB nodes from 4K-TV framebuffer allocation failures by adding a 1920×1080 kernel boot override and an Xorg 1080p preferred mode; the original `armbianEnv.txt` is retained once with an `.ice-field-backup` suffix. The Armbian service waits 15 seconds after the user service starts so X11 and the graphics driver can settle before Chromium launches. Connected X11 outputs are then set to the hardware-tested 1920×1080 at 30 Hz profile. If a TV rejects exactly 30 Hz, the agent retries 1080p at a supported refresh rate; a mode-setting failure is logged but no longer prevents Chromium from launching. Screen blanking and DPMS are disabled, and the installer's user-level autostart override prevents Light Locker from covering unattended signage. Browser output is retained under `~/.local/state/ice-field-display-controller/chromium-HDMI-1.log` (with the actual output name substituted). For recovery work, `./install-armbian.sh --safe` installs every update while leaving the display agent disabled; start it once for testing with `systemctl --user start ice-field-display-agent.service`, and enable it at boot only after the hardware proves stable.

## Create and use an Orange Pi golden image

The Armbian installer includes an early-boot setup wizard so one fully tested SD card can become a reusable golden image without making the original Orange Pi reconfigure itself. On the source node, run:

```bash
./install-personalization.sh
```

This focused installer updates only the golden-image service and requires the local administrator password. Then arm and shut down the source card:

```bash
sudo ice-field-personalize-node --prepare-image
```

The command records the source Orange Pi's stable hardware serial number, arms first-boot setup for different hardware, syncs the card, and powers the Pi off. Remove the SD card only after shutdown. Image the entire card with a trusted disk-imaging tool. A raw macOS workflow is:

```bash
diskutil list
diskutil unmountDisk /dev/diskN
sudo dd if=/dev/rdiskN of="$HOME/Desktop/ice-field-display-golden.img" bs=4m
diskutil eject /dev/diskN
```

Replace `diskN` with the SD card identified by its exact size. Choosing the wrong disk can overwrite or copy the wrong device. Press `Ctrl+T` while `dd` runs to display progress. Cards restored from the image must be at least as large as the source card.

When the original card returns to the same Orange Pi, its hardware serial matches and it boots normally. When a copied card first boots in a different Orange Pi, a local full-screen setup prompt appears before networking and asks for:

1. The display number, producing a hostname such as `ice-and-field-display-04`.
2. The friendly screen/location name, such as `Warm Room 1`.

Before waiting for answers, the wizard closes Plymouth, switches to the setup console, and gives the clone a temporary hardware-derived hostname plus fresh Linux, SSH, and Tailscale identities. This makes an unanswered setup safe to boot and remotely distinguishable. The prompt has a five-minute safety timeout; if it is not completed, normal boot continues and the setup prompt returns on the next reboot. Once answered, it updates the controller's local node/screen name and reboots. Synced media and shared channel content remain available. The clone retains the source Wi-Fi profile and remains a playback node pointed at display 01.

Tailscale authorization is intentionally not embedded in the image. After the personalized clone returns, authorize it and restore its private management address:

```bash
sudo tailscale up
sudo tailscale serve --bg --yes 8787
```

The changed SSH host fingerprint is expected. The original numbered command remains available for a manually installed or previously cloned node:

```bash
sudo ice-field-personalize-node 04
```

If the SD card exposes a writable boot partition on another computer, a plain-text `/boot/node-number` (or `/boot/firmware/node-number`) containing the desired number also starts noninteractive personalization.

Uploaded media is streamed directly to local storage rather than held in memory. Completed uploads are committed atomically, playback supports browser range requests, and an interrupted or invalid upload cannot replace the content currently shown on a screen. The controller preserves at least 1 GB of free storage and refuses to remove a file while a screen is using it.

## Reliable cursor hiding on Raspberry Pi OS Trixie

CSS cursor hiding is retained, but Chromium can cause Labwc/Wayland to redraw the hardware pointer after a channel change. Install the compositor-level support once:

```bash
./install-cursor-support.sh
```

This separate installer uses `sudo` only to install Debian's `wtype` package when needed. It backs up the user's Labwc configuration, adds a dedicated hide-and-park shortcut, discovers and reloads the active Labwc session even when installation runs through a remote shell, immediately hides the pointer, and restarts the display agent. The agent invokes the shortcut after kiosk startup and every controller revision. Moving a physical mouse can still reveal the pointer temporarily; the next display change hides it again.

## Optional boot and desktop branding

After the normal controller installation is working, run:

```bash
./install-branding.sh
```

This intentionally separate installer makes system-level changes with `sudo`. It installs Raspberry Pi's supported early-splash package and ImageMagick, generates a compliant 1920×1080 uncompressed TGA from the bundled white SVG, configures it as the early boot image, and applies a matching 2560×1440 local desktop background. The consistent navy background reduces the visual transition between firmware startup, desktop login, and the Chromium kiosk.

The installer uses the dedicated librsvg renderer to preserve the official SVG viewBox and transparency before compositing. It validates the rendered logo proportions, validates both finished canvas dimensions, and confirms that logo pixels differ from the navy background before applying either image. The finished wallpaper is centred rather than scaled by the desktop manager. These checks prevent white rectangles and distorted logos from replacing the desktop.

The generated files remain in `~/.local/share/ice-field-display-controller/branding/`. Re-running the installer safely regenerates and reapplies them after a logo or design change.

### Armbian branding

On an Armbian/XFCE display node, run this separate installer instead:

```bash
./install-armbian-branding.sh
```

It uses the same bundled white SVG to create a navy 1920×1080 XFCE wallpaper and a large, proportionate 720-pixel-wide logo for Armbian's native-size Plymouth watermark. The Plymouth background, LightDM root background, LightDM greeter, and XFCE desktop all use matching Ice & Field navy branding to minimize visible transitions. XFCE is explicitly set to center the finished wallpaper on every configured monitor and workspace, and every configured panel is set to always hide for a clean recovery desktop. Wallpaper changes occur before the initramfs rebuild so a boot-image problem cannot block desktop branding. Original Plymouth image and theme assets are retained once with an `.ice-field-original` suffix. It changes the visible Armbian Plymouth stage; an earlier board-firmware logo, if present on another model, remains a separate bootloader concern.

## Service controls

```bash
systemctl --user status ice-field-display-controller.service
systemctl --user status ice-field-display-agent.service
systemctl --user restart ice-field-display-agent.service
journalctl --user -u ice-field-display-agent.service -f
```

## Development

```bash
python3 -m unittest discover -s tests
```

