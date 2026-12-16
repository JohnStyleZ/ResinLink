# User guide

## Files and transfers

Select a printer, choose Internal or USB storage, and double-click a folder to browse it. Local and printer file lists support filtering and hover previews. Long folder paths remain on one line; hover over the path to see it in full.

Uploads target Internal storage. Printer-to-printer transfers stage a copy on the PC and then upload it to a compatible destination. Transfer progress and cancellation appear at the bottom of the window.

Internal root-file renames use a PC backup, upload under a new name, remote SHA-256 verification and only then deletion of the old name. USB writes and nested-folder renames use the optional authenticated console adapter; those operations have not been hardware-verified in the initial test set. No default credentials are provided or guessed.

## History

![History picker with demonstration jobs](images/history.png)

Choose **History…** to search previous jobs by name and view dates, results, layer counts and recorded exposure settings. Hover over a row to see the printer's recorded thumbnail. The image can remain available even if the original slice has been removed, but this depends on the printer retaining it.

**Find file** selects the current file at the recorded storage location. Missing, moved or renamed files are reported rather than substituted. **Print again…** requires review and uses the current stored file; it does not restore historical touchscreen adjustments or guarantee that the file is unchanged since the earlier job.

History records are cached per printer. Thumbnails use a bounded in-memory cache and otherwise require a connection to the printer. Refresh old history caches to obtain thumbnail addresses.

## Slice settings

Install the optional UVtools engine, select a local CTB and choose **Edit file settings…**. Supported values are immediately editable. Changed fields are selected automatically; uncheck one to leave it unchanged.

The editor supports the tested encrypted CTB v5 layout: normal/bottom exposure, bottom/transition layer counts and normal/bottom waits before and after exposure. It shows global defaults and actual per-layer ranges. Exposure/count edits rebuild the exposure profile, including transitions; custom per-layer exposure variations can change. Wait edits replace that layer group's values. Changing rest-time mode can disable legacy light-off-delay mode through the format engine.

**Save modified copy…** accepts a new filename only. The temporary result is reopened, requested values are verified, and image bytes, Z positions and unselected layer fields are preserved. No automatic upload or print occurs. Review the saved file's settings on the printer before starting a new job.

Editing a file does not update a job already loaded or paused on the printer. GOO and other CTB layouts are not supported by this editor.

## Live print controls

Review a job before **Upload & print…** or **Print…**. Pause, resume and stop use the current active task; stop requires confirmation. Timelapse can be configured while idle before a new job starts.

Live exposure/rest/layer adjustments are unsupported on tested firmware. Research controls are hidden unless started with `--experimental-parameters`; that flag does not make the legacy command route work. Heater and speed-mode setters have not been mapped. Use the touchscreen for those controls.

## Camera

The camera panel takes the video's aspect ratio at the height of the camera/current-print row, so the picture fills it without black bars on the left or right. The ratio follows each decoded frame (Saturn 4 Ultra 16K streams are 1280×720, 16:9). **⤢ Enlarge** under the camera, or double-clicking the video, opens the camera in a separate resizable window. It shows the frames the dashboard already receives, so the printer camera is not opened a second time. **Full screen (F11)** toggles full screen; **Esc** leaves full screen, or closes the window when it is not full screen. Closing it returns to the inline view.

For a printer selected in the **Cloud** list, **Start camera** shows the camera over the ELEGOO cloud (Agora RTC as a viewer; the printer streams by itself, no printer command is sent). Its status reads "Live (cloud) · 1280 × 720". The pop-out works the same for LAN and cloud cameras.

## ELEGOO cloud control (stock firmware)

Stock Saturn 4 Ultra 16K firmware accepts motion, light and job commands only through ELEGOO's cloud (the same route the ELEGOO app uses). Cloud control lives on the normal dashboard; there is no separate page.

- **Local | Cloud** above the printer list: Local shows LAN printers; Cloud shows the printers on your ELEGOO account (marked ☁). Choosing Cloud while signed out opens the sign-in popup. The last choice is remembered; `--cloud` starts in Cloud.
- **Cloud printer selected**: status cards, Internal/USB file list, Print, Delete, History and Pause/Resume/Stop all go through the cloud. Upload, download, relay and camera are LAN-only and stay disabled.
- **LAN printer selected**: everything works over LAN as before. If the same printer (mainboard ID / serial) is on your signed-in account, the list shows ☁ and the compact **CLOUD** block at the top right of the CURRENT PRINT section is enabled.
- **CLOUD block** (top right of CURRENT PRINT, beside the status lines and above the Pause / Resume / Stop row; the file panes keep their full height): connection indicator, Z position, distance, ▲ Up / ▼ Down, Home Z…, ■ STOP, Light on/off, Exposure… (during prints) and Rename…. Signed out, it is disabled and shows the link **Sign in to ELEGOO cloud to enable**.

- **Sign in** in a popup (sidebar **Cloud control (ELEGOO)**, the CLOUD block's sign-in link, or choosing Cloud) with the ELEGOO account the printer is bound to, using **Password** or **Email code** (Send code → enter the e-mailed code → Sign in). The password is never saved. You stay signed in: the session in `cloud-session.json` (app-data folder) is restored and renewed automatically; only **Sign out** (in the account popup the same sidebar button opens when signed in), or ELEGOO rejecting the session, asks you to sign in again.
- **Connection** starts by itself after sign-in (the only printer, or the last one used when several are bound) and reconnects automatically. The coloured indicator shows Connected, Connecting, Offline — retrying, or Paused — in use elsewhere (ElegooSlicer or another ResinLink took the connection; close it and click **Reconnect**).
- **Live status** refreshes every 5 seconds: Z position, light, release-film cycles, firmware, and for a running print the file, layer progress and current exposure.
- **Z axis**: move up or down by 0.01-200 mm. Moves over 10 mm ask for confirmation; moves and homing are blocked while a print is active. **STOP MOTION** sends the motor stop command at any time.
- **Light** on/off, **Pause / Resume / Stop print** (stop asks first) and **Rename printer**.
- **Live exposure**: change normal/bottom exposure (0.001-99.999 s, sent as milliseconds) and bottom layers of the running print. A confirmation lists the changes with warnings (idle printer, more than 2x change, very long normal or short bottom exposure).
- **Files**: list Internal or USB storage, read file info, start a print (asks first) and delete files (asks first, cannot be undone).
- **History**: the printer's recent jobs and details.

The firmware has no cloud command for fans, camera, timelapse toggle, heater or auto-feed; the ELEGOO app's buttons for those are not offered. A state-changing command is sent at most once: if the cloud connection drops before the printer confirms, ResinLink says so and does not resend; check the status first.

