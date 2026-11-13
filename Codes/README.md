# CSI201 Coursework I — Networked Quiz Tournament

## Running in the course environment

Extract the submission into the directory mounted by the examiner-provided
Docker image. Open three shell sessions in **the same running container** and
change to its mounted `Codes` directory in each session.

Server:

```sh
python3 server.py --host 127.0.0.1 --port 5000 --questions questions.json
```

Wait for `SERVER_READY`, then run one command per client shell:

```sh
python3 client.py --server 127.0.0.1 --port 5000 --id 101 --name Alice
python3 client.py --server 127.0.0.1 --port 5000 --id 102 --name Ben
```

When the course permits separate containers, bind the server to `0.0.0.0`,
connect the containers to the same Docker network, and set `--server` to the
server container's reachable IPv4 address or hostname. The port is selected
by the operator. No packages need to be installed inside the container.

With the supplied lab environment, put a copy of the submission directory next to
its `compose.yaml` and `Dockerfile`. From that environment directory, run
`docker compose build python`, then
`docker compose run --rm --name csi201-session --entrypoint sh python`.
Inside the shell run `cd /code/CSI201-CW-Part-I/Codes` (adjust the name to match
your directory). Open additional shells with
`docker exec -it csi201-session sh` and change to the same path. Use the image
or tag designated by the module team on Learning Mall for formal assessment.

## Terminal commands

| Command | Behaviour |
|---|---|
| `/help` | Show available commands |
| `/quizzes` | List available quizzes and their counts |
| `/rooms` | List joinable rooms and their codes |
| `/create geography` | Create a room for the selected quiz and become host |
| `/join CODE` | Join a lobby using its displayed code |
| `/players` | Show room membership and readiness |
| `/ready`, `/unready` | Change your lobby readiness |
| `/start` | Start the quiz as host once all players are ready |
| `B` or `/answer B` | Send a choice for the currently displayed question |
| `/score` | Show current or final standings |
| `/leave` | Leave your current room |
| `/quit` | Log out and close the client |

For a first game, Alice creates a room and tells Ben its code. Ben joins. Both
run `/ready`, then Alice runs `/start`. After each question is displayed,
each player can type A, B, C or D and press Enter. Lowercase choices also work.
The server pushes results and standings once everyone still in the room has
answered or the deadline expires. The next question appears after a one-second pause.

## Verification

From `Codes` inside the specified image, run:

```sh
python3 --version
python3 -B -m unittest discover -s tests -v
```

The suite uses temporary, schema-valid banks with a five-second question
limit for reproducibility. It also launches the submitted client twice and
completes a five-question quiz. The suite starts ten submitted CLI processes in two simultaneous rooms.
A separate ten-connection wire test inspects events and exact failure codes. For a live terminal
demonstration, launch ten copies of the submitted client with distinct IDs
and display names and split them into two rooms.

## Rules and limitations

- One TCP connection represents one live session. IDs are case-sensitive;
  display names are unique case-insensitively while connected. These labels
  are not verified identities.
- A room holds 2–20 players for play. Only the host can start and all members
  must be ready. A room accepts new players only in the lobby.
- The server closes a question when all remaining players answer or the
  monotonic deadline is reached. Accepted correct answers earn the listed
  points. Other outcomes earn zero. Ties sort by ascending user ID.
- A departing host is replaced by the earliest remaining member. Departed
  players remain in that match's standings, including points already earned.
  A finished room remains available to its members until everyone leaves.
- The program is IPv4, in-memory, and intended for the course environment.
  No persistence, reconnect-to-match, identity verification or encryption is
  provided. The server accepts up to 64 simultaneous connections.
- Errors go to the terminal. No log file is required. Run `/quit` to exit the
  client and press Ctrl+C in the server terminal for `SERVER_STOPPED`.
