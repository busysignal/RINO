# Signal analysis: which recordings come from the same transmitter?

Since version 2.6. The page **Signal Analysis** is only for Super Admins and Super Users. All others get "not found", and no trace of it is in the pages they see.

**A match is not proof.** Two radios of one model can look alike, and one radio changes with its temperature. The scores have been tested only with pretend radios so far. Section 6 says how to measure them with real ones.

## 1. What is recorded and measured

| | What | Size |
|---|---|---|
| Voice channel | The whole signal at 24 kHz, up to 5 minutes | 5.8 MB for each minute |
| Key-up | About 2 seconds at the SDR's full width (240 kHz), from half a second before the signal | 1 MB |
| Fingerprint | The measured values below | about 1 kB |

The receiver makes the fingerprint itself, after the signal has ended, with the lowest priority. **Recording always comes first:** while a signal is on the air, or the processor is at 75 °C or more, the analysis stands still. What waits is kept on the disk, also through a restart. The Devices page shows how many recordings are waiting.

| Value | What it says about the transmitter |
|---|---|
| Carrier error | How far its crystal is off. Good for telling single radios apart. It moves with the temperature |
| Tone deviation | How strongly it sends the CTCSS tone. It differs from radio to radio |
| CTCSS frequency | The exact tone, to about 0.01 Hz. Mostly typical for the model |
| Key-up curve, rise of the power | How its frequency settles and its power comes up. Mostly typical for the model |
| Steady oscillations | Hum or whine that is always there |
| Drift, voice deviation | Shown, but not used for the comparison |

**Every SDR has a frequency error of its own.** The server works it out from transmissions that several sites heard, and allows for it. SDRs that never heard the same transmission are not compared by their carrier.

## 2. Suggested matches

The server compares the newest 500 free transmissions with each other and with the known transmitters. Only transmissions on the same frequency are compared. For each group you see a score from 0 to 100 and what speaks for or against it.

- **Yes** puts the recordings together under a short ID such as `TX-7F3A`.
- **No** is remembered: this is not suggested again.
- **Look at them one by one** ticks them in the list below, for **Compare**.

By hand: tick recordings and choose **Same transmitter** or **Not the same**. Transmitters can be merged. A **name or callsign** is possible after at least two different transmissions were matched. It is shown only on this page.

If something new looks like a transmitter with recordings marked as possible interference, it stands at the top of the page under **Heard again**.

## 3. Marks

**Known OK**, **Possible interference** and **Test radio** apply only to the recordings that you ticked, to no others. They have nothing to do with the flag on the map. Every change is in the log.

## 4. Space

- Recordings use up to 25 GB (`max_gb`), however old they are.
- When the space is used up, the oldest go to the **archive**: up to 5 GB, for 7 days (`archive_gb`, `archive_days`). Then they are deleted. To save them: filter **In the archive**, then **Export** with the IQ of all.
- Recordings marked as **possible interference** go last. **The flag on the map protects a recording no longer.** The Admin page warns at 80 %.
- GUIDs, fingerprints and marks stay, also when the recording is gone.

## 5. Export, analysis in Claude, and results

1. On the page: choose with the filters, tick the recordings whose whole IQ you want, and press **Prepare the export**. The files hold site names, but no positions, users, addresses, passwords or tokens.
2. Give the files to Claude in a project that has the skill `rino-signal-analysis` (folder `skill/`). It measures again, compares, and writes a report and a results file. Without Claude: `python3 skill/rino-signal-analysis/scripts/analyze.py EXPORT.tar --out results`.
3. Upload the results file on the page. **Nothing changes until you accept a group.** Decisions can be taken back.

## 6. Measuring how often it is right

1. Take several radios, at least two of them of the same model.
2. Key each about 20 times for 5 seconds, spread over different days. Identify your station as usual.
3. Tick these recordings, and label them with **Test radio**, such as "Radio A".
4. Export them with the whole IQ, and give them to Claude. The report then says how many matches were right, wrong and missed, and how the values in `match.py` should be corrected.

What pretend radios showed, with 20 sites that heard 1 to 5 of them each, signals of 12 to 30 dB, and radios of five models: with 12 radios, 0 to 12 % of the pairs put together were wrong and 0 to 9 % were missed. With 30 radios, 19 % were wrong and 1 % missed. Real radios can be better or worse.

## 7. Sites on mobile data

In `receiver.conf`, or with `sudo rino-update client --setup`:

```
[upload]
cellular = yes
daily_limit_gb = 5
```

0 means no limit. Beyond the limit, reports, key-ups and fingerprints still go out, so nothing is missing on the map. The recording of the whole signal stays at the site as long as `local_keep_days` says, and is not sent later. The page says "not uploaded: daily limit".

## 8. Is the computer at the site fast enough?

`sudo rino-receiver --benchmark` says how many minutes of signal it can analyze in one hour. If it says TOO SLOW, or the number of waiting recordings on the Devices page keeps growing, tell the project: the analysis can then move to a stronger computer.
