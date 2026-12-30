# Security review for 3.0

An independent reviewer read 2.8.0 and wrote 32 change requests, CR-039 to CR-070. This is what became of each, and the test that shows it. All tests run at each upload to GitHub, and a release needs them. **They ran with pretend radios. Real SDRs, a Raspberry Pi and a real mail provider were not part of them.** The reviewer has not yet checked 3.0.

| CR | Subject | Result | Test, in `tests/` |
|---|---|---|---|
| 039 | One site ID, one token, checked before the database | Done | `test_one_token_and_one_site` |
| 040 | Limits in layers | Done: nginx for each address, RINO for each receiver and for wrong tokens | `test_wrong_tokens_do_not_hold_up_receivers`, `test_one_receiver_cannot_take_everything` |
| 041 | Signed requests against replay | **Not in 3.0,** decided by the project. TLS protects the way, and a report that comes twice changes nothing | |
| 042 | Changing a token without a gap | Done | `test_security_s1.py` |
| 043 | Revoked while a request runs | Done: checked again when it is stored | `test_security_s2.py` |
| 044 | The server checks the code | Done: box, code, and a second yes before a known receiver is replaced | `test_the_server_compares_the_code_too` |
| 045 | Invitations | Done. Open joining is off | `test_only_invited_receivers_may_ask`, `test_the_update_turns_open_joining_off` |
| 046 | Revoked tokens stay revoked | Done, also after removing a site and restoring a backup | `test_a_removed_receiver_cannot_come_back_with_its_token`, `test_restoring_a_backup_brings_nobody_back` |
| 047 | Strict bodies | Done. Size, types and numbers were checked before | `test_json_has_one_meaning`, `test_cr009_malformed_input_changes_nothing` |
| 048 | Lines with an end, room for heartbeats | Done | the two of CR-040 |
| 049 | Slow uploads | Done | `test_security_s2.py` |
| 050 | One original | Done | `test_only_one_original` |
| 051 | Descriptions | Done | `test_security_s2.py` |
| 052 | Making room | Done. Left: descriptions, up to 64 kB each, do not count in the storage limit | `test_security_s2.py` |
| 053 | Versions of fingerprints | Done | `test_every_fingerprint_is_kept` |
| 054 | Files missing at the receiver | Done | `test_security_s1.py` |
| 055 | Requests from other websites | Done: a header that only the server's own pages can send, and the origin | `test_other_websites_change_nothing` |
| 056 | A code for high-risk changes | Done: once after each login. The 15 minutes for the password stay | `test_a_trusted_browser_needs_a_code_for_high_risk_changes` |
| 057 | Signed releases | Built and tested. **Works from the first release with keys on** | `test_only_what_was_signed_is_installed` |
| 058 | Redirects | Done | `test_security_s1.py` |
| 059 | Map link | Done | `test_a_map_link_ends_and_can_hide_names` |
| 060 | Counters | Done, without numbers that connect single log entries | `test_counters_and_alerts` |
| 061 | Rights for each address | Done: allowed and refused, for each role and each address | `test_every_address_of_receivers_needs_its_own_token`, `test_rights_of_every_role_on_every_route` |
| 062, 063 | Stored request numbers; a formal description of the API | **Not in 3.0,** decided by the project | |
| 064 | Malformed answers at the receiver | Done | `test_security_s1.py` |
| 065 | Client certificates | **Not in 3.0,** decided by the project: docs/OPERATIONS.md, section 5 | |
| 066 | Secrets at the receiver | Done: 3 old settings files instead of 20, the invitation is left out of bundles | `test_receiver_hardening.py` |
| 067 | Tests that stop a release | Done | this list |
| 068 | Isolation | Done | `test_isolated_receivers_change_nothing` |
| 069 | Alerts | Done | `test_counters_and_alerts` |
| 070 | Safe settings | Done: open joining and lab mode are shown as alerts, the server's program has fewer rights | installation test on GitHub |

## Found besides

- Results of an analysis were refused if they arrived in pieces.
- An installer that was started from a file asked no questions.

## Load

One process on a virtual computer: 25 receivers, 50 open maps, 20,000 transmissions in the database.

| | Without signals | 12 receivers report a signal at once |
|---|---|---|
| Processor, with the test's own clients | 1.1 % of a core | 4.4 % of a core |
| To each open map | 17 kB/s | 54 kB/s |
| Memory | | 143 MB, with the test's own clients |

A flood of 1,500 requests with wrong tokens, from the same address as a good receiver: each request of the good one was answered.

Receivers of version 2.5.0 reported to a 3.0.0 server, with recordings, and nothing was refused.
