# Implemented application-layer protocol

This describes the actual pair. It must be understood and incorporated into the
team's Development Documentation; citing the optional appendix is insufficient.

## Framing

One persistent raw TCP connection per client. Each message is a UTF-8 JSON object
followed by LF. Embedded newlines are JSON-escaped. Payloads are at most 65,536
bytes excluding LF; empty lines are ignored. Valid Unicode is encoded directly
in UTF-8; lone surrogate code points are escaped. This keeps a legal 20-quiz
Unicode catalogue within the frame limit. Incomplete bytes are buffered; all
complete lines are decoded, regardless of TCP fragmentation/coalescing.

Malformed UTF-8, non-object JSON, NaN/Infinity and excessive nesting receive a
recoverable JSON error for that frame. Oversized complete or partial frames close
only that connection; a final error reply is not guaranteed.

## Envelopes

Request:

```json
{"request_id":"r1","op":"HELLO","user_id":"alice","name":"Alice"}
```

request_id: printable string of 1–128 characters, or integer 0 through 2^63−1
(excluding boolean). op is case-sensitive. The client generates UUID hex IDs.
Fields are top-level, with no payload wrapper or separate session token.

Response:

```json
{"type":"response","request_id":"r1","ok":true,"message":"Welcome, Alice"}
```

Rejected operations use ok:false and a human-readable error. Invalid request IDs
are returned as null. Malformed JSON produces type:error and error text without a
correlatable request ID. Server updates use type:event and event plus room_id.
Request IDs correlate replies, not replay protection: repeated commands are
processed under current state rules. Duplicate answers are rejected explicitly.

## Operations

| op | Required additional fields | Successful response |
| --- | --- | --- |
| HELLO | user_id, name | message |
| LIST_QUIZZES | none | quizzes: quiz_id/title/description/question_count |
| CREATE_ROOM | quiz_id | room_id, message |
| LIST_ROOMS | none | rooms: room_id/quiz_id/host/players/status |
| JOIN_ROOM | room_id | room_id, message |
| PARTICIPANTS | none | host, participants: user_id/name/ready/score |
| READY | none | message |
| START | none | message |
| ANSWER | room_id, question_id, answer | message, room_id, question_id |
| LEAVE | none | message |
| QUIT | none | message |

All except HELLO require a registered connection. HELLO is accepted once;
identity and membership belong to the socket. Active user IDs and trimmed display
names must both be unique across the server. Both comparisons are case-sensitive;
`Alice` and ` Alice ` conflict as names, while `Alice` and `alice` are distinct.
A failed login reserves neither identifier; disconnect cleanup releases both.
Names must be printable, nonblank strings of at most 40 characters before trimming.
Invalid required field types,
unknown operations/IDs and invalid states produce rejected responses. Unknown
extra fields are ignored. The server owns host status, scores and deadlines.

```json
{"request_id":"r9","op":"ANSWER","room_id":"A1B2C3","question_id":"NET001","answer":"B"}
```

The socket's room and active question must match. A stale answer cannot score on
the next question. Only A/B/C/D are accepted; the CLI uppercases user input. The
CLI captures the last displayed room/question when a line is read and preserves
that context while queued. Explicit `answer NET001 B` additionally checks the ID.

## Server events

All room events contain room_id.

| event | Other fields |
| --- | --- |
| participant_joined | user_id, name |
| participant_left | user_id |
| host_changed | host |
| ready_changed | user_id |
| game_started | none |
| question | number, total, question |
| question_result | question_id, correct_answer, points, results |
| leaderboard | leaderboard |
| game_finished | none |

question contains only question_id/text/options/time_limit/points. The answer is
never copied to an open question. Results contain user_id/name/answer/correct/score;
score is cumulative; an unanswered submission is represented by JSON null in the
answer field (shown as `-` by the CLI). Final ranking rows contain user_id/name/score,
sorted by descending score then ascending case-sensitive ID.

connection_closed/network_error are local notifications, not wire events. Queued
events from a room already left are ignored. help/status are local commands.

## State and rules

Connections go unregistered -> logged in -> optional room membership. Each socket
belongs to at most one room. Rooms go waiting -> playing -> finished. Only the
host starts, with at least two players and all ready. No unready, join-during-play
or in-place restart. A member may leave at any time. The earliest remaining member
becomes host; play continues. Departed players disappear from later results and
final ranking. Any room remains while at least one member is present, including
a match with one remaining player. The last departure closes and removes the
room and signals its own cancellation event to wake the game worker. Finished
rooms likewise remain until all leave.

The server validates the entire bank before listening, retains file order and
sets a time.monotonic deadline before queuing a question. The first valid on-time
answer counts; accepted correct answers earn the configured points. Wrong/missing
answers earn zero. Duplicates/late answers cannot overwrite an accepted answer.
Results are published at the deadline even when everyone answers early. Shutdown
interrupts waits without revealing answers prematurely.

## Concurrency and shutdown

One reader per connection, one FIFO writer per connection, one worker per playing
room. A shared reentrant lock protects identity, room state, membership, readiness,
answers and scores. Responses/events are enqueued during protected transitions.
The game worker receives the original room object at START and checks that the
room ID still maps to that same object before opening, settling or finishing a
question sequence. A replacement room cannot inherit an old worker even if its
ID is reused. Each room has a cancellation event; only its final departure or
server shutdown signals it. Shutdown signals all room events to interrupt waits.
Client.send never waits for socket I/O; only the writer calls sendall. Each outbox
has 128 slots. Full outbox or one-second write timeout closes only that peer.
Read timeouts simply recheck shutdown. No blocking write holds the room/state lock.

The client matches responses with per-request queues and wakes waiters on
connection loss. A bounded input queue and single console-output loop display
events while an input daemon waits on unbuffered OS reads; it does not own the
Python buffered-stdin lock during interpreter exit. Keyboard EOF/Ctrl+C exits.

The server tracks connections before login too. Shutdown stops game waits, closes
the listener and all connections, and joins workers within a bounded wait. There
is no database, persistent result store or comprehensive audit log.

## Verification and residual limits

Tests cover framing, malformed fields, stale/duplicate answers, queue overflow,
blocked writers, Unicode metadata, ten paired clients/two complete tournaments,
scoring, ranking, host migration, identity release, pre-login shutdown and an
actual CLI receiving a question with idle stdin. Run them in the official image.

This trusted-coursework deployment has no passwords, TLS, connection cap, login
expiry, rate limiting, persistent scores or reconnection/resume. No production
security claim is made. Plain terminal output sanitizes control characters but
does not redraw partially typed characters or animate a countdown. Record these
limits honestly in the report.
