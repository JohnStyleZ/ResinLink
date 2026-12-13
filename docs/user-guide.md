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
