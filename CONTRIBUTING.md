# Contributing

Use Python 3.12 and run the mocked unit suite before submitting a change:

```powershell
python -m unittest discover -s tests -v
```

For UI changes, test keyboard input, long names/paths, an offline printer and closing a dialog while background work is pending. Include a screenshot made with demonstration data.

Keep device-independent tests offline. Hardware tests should be opt-in and clearly state which printer state or storage they can change. Never add automatic print starts, default credential guessing or firmware installation to discovery and diagnostics.

Treat firmware support as measured behavior. Record the printer model, firmware, command and observed response. An acknowledgement is not proof that a setting changed. Do not promote an unverified route to a normal control.

File edits must preserve originals. Keep byte-level checks for image data, layer Z positions and unselected metadata. Unsupported formats should fail clearly.

Before sharing logs or fixtures, remove credentials, real printer IDs, IP addresses, personal paths and private model/job names. Use generated fixtures or redistribution-permitted samples. Do not submit printer firmware images or recovery dumps.

Keep pull requests focused. Explain the behavior change, validation performed and any hardware limitations. Contributions are offered under the project's AGPL-3.0-only license; retain applicable third-party notices.
