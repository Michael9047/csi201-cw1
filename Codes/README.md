# CSI201 Networked Quiz Tournament

Code and test handoff revised 3 December 2026. Python 3.12 Standard Library,
raw TCP sockets and CLI only. No installation step, GUI, database or external
service is required. This is not the complete assessed submission: the team must
provide the report, video and contribution evidence, and rerun assessed checks
inside the examiner-provided Docker image. No official Docker run is claimed.

## Files

- `server.py`: bank validation, identity, rooms, timing, scoring and socket lifecycle.
- `client.py`: plain-terminal commands, event display and response matching.
- `protocol.py`: shared bounded UTF-8 JSON-line framing; keep beside both programs.
- `questions.json`: two quizzes, five questions each; server-only input.
- `tests/`: standard-library unit and real TCP integration tests.
- `PROTOCOL.md`: actual protocol, state, timing, concurrency and errors.
- `HANDOFF_zh.md`: Chinese Docker testing and handoff instructions.

## Run

Work in this directory (`Codes` in the ZIP). Terminal 1:

```bash
python3 server.py --host 127.0.0.1 --port 5000 --questions questions.json
```

Expect `SERVER_READY 127.0.0.1:5000` after validation and listening. Address, port
and file path come from arguments; 5000 is an example, not hard-coded.

Terminal 2:

```bash
python3 client.py --server 127.0.0.1 --port 5000 --id alice --name Alice
```

Terminal 3:

```bash
python3 client.py --server 127.0.0.1 --port 5000 --id bob --name Bob
```

For official execution, run all three inside the same official container in
separate attached terminals, or follow the module team's networking instructions.
The image name/tag is intentionally not invented. See `HANDOFF_zh.md`.

## Example workflow

1. Alice: `quizzes`, then `create network-basics`; record the room ID.
2. Bob: `rooms`, then `join ROOM_ID` using the returned room ID.
3. Both: `players` to inspect, then `ready`.
4. Alice: `start` (host only; at least two players; everyone ready).
5. For each question: `answer B`, or explicitly `answer NET001 B` with its ID.
6. Wait for the server deadline. Results and the next question appear automatically.
7. Read the final leaderboard. `leave` to enter another room; `quit` to disconnect.

The sample has 30-second limits: five questions take about 150 seconds. Events
display without pressing Enter. No colour or terminal cursor control is required.

## CLI commands

| Command | Purpose |
| --- | --- |
| `help` | List commands |
| `quizzes` | List public metadata, without questions or answers |
| `create <quiz_id>` | Create a waiting room and become host |
| `rooms` | List waiting/joinable rooms |
| `join <room_id>` | Join a waiting room |
| `players` | List ID, name, role, readiness and points |
| `ready` | Mark ready; there is no unready command |
| `start` | Host starts after everyone is ready, minimum two players |
| `answer B` | Answer the displayed question once, A/B/C/D |
| `answer NET001 B` | Explicitly identify the displayed question |
| `status` | Display local room and open-question state |
| `leave` | Leave room, remain connected |
| `quit` | Receive goodbye and disconnect |

User IDs: case-sensitive, 1–32 ASCII letters/digits/underscores/hyphens, unique
while active. Names: printable strings of 1–40 characters, stored trimmed and
unique across active connections. Name comparison is case-sensitive after trimming:
`Alice` and ` Alice ` conflict; `Alice` and `alice` are distinct. Rejected logins
reserve neither the ID nor the name; disconnect cleanup releases both. Room IDs
are case-insensitive. EOF/Ctrl+C exits a client. Ctrl+C stops the server and
closes logged-in and pre-login sockets. CLI input lines are limited to 4096 bytes.

## Repeatable verification

From `Codes`, inside the examiner-provided image:

```bash
python3 --version
python3 -B -m unittest discover -s tests -v
```

Require Python 3.12. The suite normally takes 30–45 seconds. It starts temporary
loopback servers and generates valid five-question/five-second banks. It uses
the submitted QuizClient implementation and an actual CLI subprocess. Raw-socket
cases additionally check framing and invalid input. These supplement, not replace,
the required paired CLI demonstration.

To capture a fresh official-container log:

```bash
python3 -B -m unittest discover -s tests -v > /tmp/test_results.txt 2>&1
cat /tmp/test_results.txt
```

`/work` may be mounted read-only; write logs to `/tmp`. While the container is
still running, copy the log from a host terminal (replace the container name if
needed):

```bash
docker cp csi201-cw1-test:/tmp/test_results.txt ./test_results.txt
```

Copy before leaving a container started with `--rm`; its temporary files are
removed on exit. Check the test command's exit status before running `cat`;
printing a log does not establish that the tests passed.

Local macOS checks are diagnostic only. Generate all assessed evidence and visual
materials in accordance with the course rules from the team's own official runs.

## Assumptions and known limits

- Only the server reads the bank. A valid replacement may contain 1–20 quizzes,
  each 5–50 questions. The submitted sample contains two quizzes.
- Validate the whole file before listening. Maximum size is 1,048,576 bytes.
  Extra object fields are allowed except `options` must have exactly A/B/C/D.
  Integer fields reject booleans and floats; non-JSON NaN/Infinity are invalid.
- Quiz titles, descriptions, question text and option text must be printable
  Unicode (`str.isprintable()`); an empty description is allowed. Tabs, newlines,
  control characters, zero-width spaces and lone surrogates are rejected.
  Printable Chinese and emoji are accepted. Minimum text lengths are checked
  after trimming; maximum lengths apply to the original strings.
- Questions follow file order. The configured time_limit is a monotonic server
  deadline. All players answering early does not close a question early.
- The first valid on-time answer for the current room/question counts. Correct
  answers earn configured points; wrong/missing answers score zero. Rejected
  late/duplicate answers never replace an accepted answer.
- Correct answers are revealed only in closed-question results. Ranking is by
  descending score, then ascending case-sensitive user ID.
- Host leaves: transfer to the earliest remaining room member. Play continues;
  departed members are excluded from subsequent results and final ranking.
  A room remains while at least one member is present; an ongoing match continues
  even with one player. The last departure closes the room, wakes its game worker
  and removes it. Workers are bound to their original room instance, so reuse of
  a deleted room ID cannot receive an old match's events or scores.
  Finished rooms remain until everyone leaves. There is
  no joining during play, in-place restart or session resume.
- A per-client 128-message outbox and one-second socket timeout prevent blocking
  writes under the shared state lock. Full queues/slow writes disconnect that peer.
- No password authentication, TLS, persistent scores, connection cap, idle-login
  expiry, rate limiting or comprehensive denial-of-service protection is provided.
- Plain-text events may share a line with characters currently being typed; no
  Enter is needed to refresh. Unicode column widths vary with terminal fonts.
  There is no live countdown animation.

The protocol is our implemented JSON-line design; it does not claim compatibility
with the optional length-prefixed reference. Both updated sides must be used.
