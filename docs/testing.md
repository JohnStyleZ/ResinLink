# Tested behavior and limits

The initial device set consisted of Saturn 4 Ultra 16K printers on firmware V1.5.9 and V1.2.3. This is not a claim of compatibility with every SDCP model.

| Area | Evidence | Limit |
| --- | --- | --- |
| Discovery, status, file inventory | Observed on both test printers | Other models need measurement |
| HTTP downloads | A complete 98-file recovery was verified on the primary test printer | Depends on firmware exposing that storage |
| Internal upload/rename and USB-to-Internal relay | Disposable-file tests with verification | USB destination writes and authenticated console operations remain unverified |
| Camera | Known-model RTSP stream decoded | Firmware stream-session leaks can affect availability |
| Print history | Read 48 records and their details on V1.5.9 | Retention and completeness are controlled by the printer |
| History previews | Recorded BMP fetched and rendered through the hover event path | Image can be missing or require printer connectivity |
| CTB v5 editing | All 98 recovered files read; temporary edits reopened and checked byte-for-byte outside selected metadata | Physical print acceptance of edited slices remains unverified |
| Start/pause/resume/stop and timelapse writes | Command construction, task guards and queue behavior covered by mocks | No broad hardware validation claimed |
| Live parameter adjustment | Legacy command test timed out and operator observed no change | Unsupported; hidden by default |
| Heater and speed mode | No verified setter | Touchscreen only in this client |

The unit suite runs offline with generated data and mocks. Additional local UI tests exercised direct value entry, history filtering, confirmed reprint queueing, hover thumbnails and long-path alignment. Private slice files, device addresses, screenshots and firmware artifacts are not included as fixtures.

When adding hardware results, distinguish a response from an observed effect. State model/firmware, read-only versus state-changing actions, and what was independently verified. Do not treat an `Ack: 0` response as a settings readback.
