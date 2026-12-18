## Offline snapshot replay (#62)

Run `PYTHONPATH=lab python -B -m pytest -q lab/test_snapshot.py` with the existing HTTPX test environment.
Only an injected mock handler on the synthetic documents.invalid origin can respond. The tests cover explicit
intent, redirect and body limits, content/digest checks, fixture fetch time, no cookie carryover and refusal.
A PDF header identifies a candidate for the parser. It cannot verify PDF contents, reported facts or publication dates.
No live DNS, public URL fetching, storage, wall-clock timeout enforcement or parsing is included.
Keep this offline until a transport pins the validated public address at each hop and enforces a total budget.

### Limits on the offline path

Run both lab/test_snapshot.py and lab/test_snapshot_limits.py. Monotonic observations
bound the acceptance of replies to five seconds per hop and fifteen in total. Repeated
canonical targets are refused before another call. The synchronous fixture can still
stall; this mechanism discards late responses, and cannot interrupt an uncooperative handler.
The URL remains restricted to HTTPS documents.invalid with injected mock transport.
Accept a single supported Content-Type and valid UTF-8 only for text.
