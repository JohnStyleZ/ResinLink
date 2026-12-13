# Publishing this prepared repository

Nothing in this package creates a GitHub repository, uploads files or publishes a release automatically.

1. Review `LICENSE` and the selected AGPL-3.0-only project license. Third-party licenses remain separate.
2. Work from the clean source archive. Review the source and documentation, including feature limits in `docs/testing.md`.
3. Initialize a Git repository on `main`, inspect the staged files and make the first commit under your own Git identity.
4. Create a GitHub repository under the intended owner and push only the reviewed source. Avoid initializing a second README/license on GitHub if the local repository already contains them.
5. Enable dependency alerts, secret scanning/push protection where available, and private vulnerability reporting. These repository settings have not been configured by this preparation.
6. Run the Windows CI workflow. It installs dependencies, runs offline unit tests and performs a source startup check. It does not contact printers or publish builds.
7. Build a clean portable beta using `docs/building.md`. Include its bundled notices and sources. Use the prepared beta release notes as a starting point and accurately state the validation performed.

Repository description suggestion: **Windows LAN manager for SDCP resin printers: files, history, thumbnails, camera and CTB v5 settings edits. Community beta.**

Suggested topics: `resin-printer`, `elegoo`, `sdcp`, `pyside6`, `3d-printing`, `windows`.

The existing private development workspace and recovery directory should never be uploaded wholesale. The prepared source archive contains no printer downloads, personal settings, original device logs or firmware dumps.
