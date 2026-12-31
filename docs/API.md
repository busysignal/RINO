# Messages between receiver and server

Everything goes over HTTPS to `/api/v1/`, with the headers `X-Site-ID: SITE-01` and `Authorization: Bearer TOKEN`. Bodies are JSON objects without compression. **Since 3.0** each of the two headers must be there exactly once, the site ID in capitals, and `Content-Type` must be `application/json` (otherwise 415). A name that is there twice, NaN or Infinity gives 400. Times are UTC in seconds since 1970, sizes are bytes, and 1 MB is 1,000,000 bytes.

Fields marked * are needed. Unknown fields are ignored. A field with a wrong type or value gives **400** with a text that names it, and nothing is changed.

**Limits since 3.0:** one receiver may make 20 requests in a second on average and 200 at once. After 30 wrong tokens in a minute for a site ID, or 300 from one address, further ones are refused without a look at the database. Both answer **429** with `Retry-After`. **503** means that the server has too much to do. An isolated receiver gets **401**. In all these cases the receiver keeps what it has and tries again.

## POST /api/v1/heartbeat, every 15 seconds, or as the answer says

| Field | Meaning |
|---|---|
| `time`* | The receiver's clock now |
| `lat`*, `lon`* | Position from receiver.conf. It never changes the approved position. Not for mobile receivers |
| `mobile`, `gps` | Since 3.2, only from mobile receivers, instead of a position: `true`, and `ok`, `lost`, `typed` or `none`. 409 if it was accepted as a fixed one |
| `name`, `version` | Friendly name, RINO version |
| `sdrs` | At most 3: `name`*, `ok`*, `driver`, `error`, `noise_dbfs`, `lost_ms`, `channels` with `frequency`*, `ctcss`*, `squelch_db` |
| `health` | Since 1.8: `queue_pending`, `queue_rejected`, `queue_corrupt`, `queue_oldest_s`, `queue_bytes`, `lost_recordings`, `live_dropped`, `orphans`, `clock_synced`, `clock_error_ms`, `disk_free`. Since 3.4 what is done about a lost SDR: `recovery` (turned on), `recovery_whole` (no SDR works), `recovery_since`, `recovery_restarts` of `recovery_limit`, `recovery_losses`, `recovery_tried` (SDRs for which the one restart was used), and in 30 days `recovery_month` (restarts), `recovery_reboots`, `recovery_resets` |

| `system` | Since 2.0: `boot_id` (a hash of Linux's boot number), `booted`, `started`: when the computer and the program started |
| `remote` | Since 2.0, see below |

Answer: `{"ok": true, "time": ..., "max_upload_mb": 100}`. Since 2.0 it can also hold `again`, the seconds until the next heartbeat, and `settings`, an order.

### Joining (since 2.1)

`POST /api/v1/enroll` is the only address that needs no token: `site`, `name`, `lat`, `lon`, `version`, `sdrs` (up to 3 lines of text) and `token_sha256`, the SHA-256 of a token that the client has made, as 64 hex digits, and since 3.0 `invite`, the invitation. Answer 202: `code`, which the client can also compute by itself, and `days`, how long the request waits. 403: it is not invited, or this server takes no requests. With `join = queue` (since 3.1) a client without an invitation gets 202, too, and waits in a separate list; the answer does not tell whether the site ID exists. 429: too many wait. 429: too many.

The code is the first 5 bytes of SHA-256 of `rino join SITE TOKEN_SHA256`, as base32 with a dash.

`GET /api/v1/hello`, with site ID and token as always, answers 200 once the client is accepted, and 401 before. Since 2.8 the 401 has a `state`: `waiting`, `refused`, `revoked` (this token will never work again), `isolated` (since 3.0) or `unknown` (it has not asked, or nobody answered within 7 days). A request to join with a token that was used before gets 409 with `new_token`: the client must make another.

**New token** (2.8): if the answer to a heartbeat has `new_token`, the client makes one and sends its hash with `POST /api/v1/token`, `{"token_sha256": ...}`, signed in with the present one. The present one works for another 24 hours. `position` in that answer is the place that a Super Admin has corrected.

### Settings from the dashboard (since 2.0)

The receiver reports in `remote`: `allow`, `revision` (0 = none yet), `sha256`, `source`, `settings` (what its radios are really running), `limits` (`driver`, `sample_rate`, `iq_rate` of each radio), and `result` of the last order: `revision`, `state` (`applied` or `failed`), `detail`.

Since 2.0.2 the answer to a heartbeat also holds `deployment`, the name for the client's status page, and `health` may hold `temperature_c`.

The order in the answer: `revision`, `settings`, `sha256`, `by`, `role`, `reason`, `issued`. It is repeated with each heartbeat until the receiver reports that revision or a failure. A receiver takes only a higher revision than the one it has.

`settings` always has this form, for all radios of the receiver:

```
{"sdrs": {"sdr1": {"channels": [[441625000, 162.2]], "squelch_db": 8.0, "gain": null,
                   "ppm": 0.0, "report_without_tone": false}},
 "recording": {"pre_s": 0.5, "max_s": 300.0}}
```

`sha256` is that of this JSON with sorted keys, without spaces, whole Hz as integers and the other numbers as floating point. `canonical()` and `digest()` are the same in `remote.py` and `devices.py`; a test compares them.

## POST /api/v1/reception

`state` is `start` when a signal appears, `update` every 2 seconds, and `end` once. The first two are only for the live map and may get lost. The last one is final: once stored, it never changes.

| Field | Meaning |
|---|---|
| `id`* | `SITE_sdrN_FREQUENCY_YYYYMMDDTHHMMSSmmmZ`, unique for each signal |
| `guid` | Since 2.5: a UUID in small letters that the client makes for each recording. It is also in the SigMF file, as `rino:guid`. A GUID that another recording has is refused with 409 |
| `state`*, `sdr`*, `frequency`* (Hz) | |
| `start`* | When the signal began. See "Time" below |
| `end` | Needed with `state: end`, unless `incomplete` |
| `duration`*, `iq_rate`* | Seconds, samples per second |
| `iq_samples` | Samples in the file. The upload must have exactly 4 bytes for each |
| `ctcss_ok`*, `ctcss_expected`, `ctcss_measured` | Tone in Hz |
| `snr_db`, `snr_max_db`, `snr_avg_db`, `rssi_dbfs`, `offset_hz` | Signal, the last three over the whole reception |
| `lost_ms` | Since 1.8: samples that are missing |
| `incomplete` | Since 1.8: the recording was cut short, so its end is unknown |
| `clock_synced`, `clock_error_ms`, `clock_jump` | Since 1.8: the state of the receiver's clock |

Answer: `{"ok": true, "iq": "wanted"}`. `stored` and `deleted` mean that the file is not needed.

## PUT /api/v1/reception/ID/keyup and /print

Since 2.6. `keyup` is the key-up at the full width: 8-bit I and Q, with `X-SHA256`, after the final report. The report describes it in `keyup`: `rate`, `samples`, `before_s` and `scale`. The answer to the report says `"keyup": "wanted"`. `print` is the fingerprint, JSON with `guid` and `print`. A later one replaces it. `"iq_held": true` in a report says that the IQ stays at the site, because its daily limit is reached.

## PUT /api/v1/reception/ID/iq and /meta

`iq` is the recording: 16-bit little-endian I and Q. It needs `Content-Length` and `X-SHA256`, and can be sent only after the final report. `meta` is its SigMF description, at most 64 kB. If it has a `rino:guid`, this must be the one of the report.

## Mobile receivers (since 3.2)

A reception can have `path`: at most 3000 points `[seconds since start, latitude, longitude, dB above noise or null, age of the GPS reading in seconds or null]`, and `typed`: `true` if the position was entered by hand. The server shows the reception at the strongest point whose age is at most 10 seconds.

**Trail:** if the answer to a heartbeat has `trail`, somebody asked for it. The client then sends `POST /api/v1/trail` with `{"days": {"2026-12-30": SHA-256, ...}}`. The answer `want` lists the days that the server does not have. Each of them goes to `PUT /api/v1/trail/DAY` as text, with `X-SHA256` and one line for each point: `unix_time,latitude,longitude,speed_kmh`. With an empty `want` the request is done. 409: a longer trail of that day is stored already.

`POST /api/v1/enroll` takes `mobile`: `true`, and then needs no position.

## Answers and what a receiver does

| Code | Meaning | Receiver |
|---|---|---|
| 200 | Stored, or already there and identical | Done |
| 400, 409, 413 | Wrong content, contradiction, too large | Sets it aside as `.rejected` and goes on |
| 401, 403 | Unknown, expired or revoked token | Keeps everything and waits |
| 411, 415 | No length, compressed body | Does not happen with RINO's receiver |
| 422, 500 | Damaged on the way, fault with this one | Tries this one again later, and goes on with others |
| 429, 502, 503, 504, 507 | Busy, not running, storage full | Keeps everything and waits, 7 seconds to 13 minutes, or as `Retry-After` says |

## Time

A block of samples is stamped when it arrives from the SDR. `start` is that time, less the length of the block (0.05 s), so the real start is up to about 0.1 s earlier because of the buffers in between. During one reception the receiver counts with a clock that cannot be set, and says so in `clock_jump` if the system clock was set meanwhile. The server stores its own time of arrival separately. It marks the time as uncertain if the clock was not synchronized, was set, may be more than 2 seconds off, or lies in the future. Such a report is not combined with those of other sites.
