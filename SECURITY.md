# Security

ResinLink is a beta desktop client for a trusted local network. Some printer firmware exposes unauthenticated LAN file/control services. The optional console adapter uses unencrypted Telnet and requires operator-supplied credentials, held in memory for the session. Do not expose printer ports to the Internet.

The app restricts network targets to private IPv4 addresses. Historical thumbnails must come from the selected printer; redirects and oversized images are rejected. File-edit output is created under a new name and verified before publication. These checks do not make printer firmware secure or replace operator review.

Keep credentials, application data, downloaded slices and firmware dumps out of issue attachments and Git history. Never post real passwords or password hashes.

After this repository is published, report sensitive vulnerabilities through its private vulnerability-reporting feature if enabled. If it is not enabled, open a public issue asking the maintainer to establish a private channel; omit exploit details and private data until one exists. No private reporting address or service is currently configured by this source package.

The supported development baseline is the current beta branch on Python 3.12. There is no long-term support or guaranteed response-time policy yet.
