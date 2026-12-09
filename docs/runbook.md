# Setup and demo runbook

Run these commands from the project directory in PowerShell. For Windows Command Prompt, use the [Command Prompt equivalents](#windows-command-prompt). To run the planner as the Nuxt web service with the Python planning engine, use [Nuxt service from Command Prompt](#nuxt-service-from-command-prompt). The simulator and planner run as separate processes. Python 3.11 or newer is required. The runtime dependency list is in [requirements.txt](../requirements.txt). The existing Docker and Compose files run the simulator, and the planner service still runs separately.

## Clean setup

```powershell
python -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
& $python -B -m unittest discover -s tests
```

Linux and macOS use `.venv/bin/python` in place of the Windows executable and shell syntax appropriate to the host. A network-restricted install can use a trusted local wheelhouse with `-m pip install --no-index --find-links <wheelhouse> -r requirements.txt`. The application needs no JavaScript build step. The optional evaluation replay uses `tiktoken` and the public `o200k_base` encoding data. The runtime and practice demo do not require them.

## Launch

In a simulator terminal, select practice data and start a fresh manual instance.

```powershell
$env:PYTHONUTF8 = '1'
$env:PORT = '8090'
$env:MODE = 'manual'
$env:ALLOW_RESET = '1'
$env:SCENARIO = (Resolve-Path -LiteralPath 'scenarios/practice1.json').Path
& .\.venv\Scripts\python.exe -B app/server.py
```

In a planner terminal, supply distinct planner and approver tokens from your local secret store. Each token must have at least 32 characters without whitespace. To generate one locally, use `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Store each value privately. Keep credentials out of source, screenshots, and URL query parameters.

```powershell
$env:SIMULATOR_URL = 'http://127.0.0.1:8090'
$env:PLANNER_BIND = '127.0.0.1'
$env:PLANNER_PORT = '8091'
$env:PLANNER_STATE_DB = (Join-Path (Get-Location) 'planner-state.sqlite3')
$env:PLANNER_ENABLE_MODEL = '0'
& .\.venv\Scripts\python.exe -B planner_service.py
```

Open [Planning Desk](http://127.0.0.1:8091/) and sign in with the appropriate token. Check the two read-only simulator endpoints from a terminal.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8090/clock'
Invoke-RestMethod 'http://127.0.0.1:8090/briefing'
```

| Configuration | Purpose |
| --- | --- |
| `SCENARIO`, `PORT`, `MODE` | Simulator input file, listening port, and manual or auto clock. |
| `ALLOW_RESET` | Enables practice controls when `1`. Set to `0` for the unseen run. |
| `DAY_SECONDS` | Auto-mode day length. Use enough time for human review and approval. |
| `SIMULATOR_URL` | Base URL for the simulator. Keep it stable for the commit journal. |
| `PLANNER_BIND`, `PLANNER_PORT` | Planner listen address and port. Default to loopback and 8091. |
| `PLANNER_TOKEN`, `APPROVER_TOKEN` | Separate browser and API access credentials. |
| `PLANNER_STATE_DB` | Persistent journal path. Use a distinct path for each isolated rehearsal or evaluator run. Preserve it until unresolved submissions have been reconciled. |
| `PLANNER_ENABLE_MODEL`, `OPENAI_API_KEY`, `PLANNER_MODEL` | Optional provider extraction. The default is rules only. The configured model alias is `gpt-4o-mini` unless overridden. |

## Five-minute practice demonstration

1. Start Practice 1 and open **Materials**. Identify the simulator day, active draft revision, projected shortage, demand driver, and promised versus estimated arrival.
2. Open **Jobs** and **Machines**. Follow one order across its route and identify the station sequence, remaining capacity, and proposed overtime.
3. While the draft is open, inject a breakdown in the practice simulator. Alternatively, approve through Day 5 and use the scenario's scheduled Day 6 outage and rush notice. Capture the original and revised plan.

   ```powershell
   $change = @{
     type = 'breakdown'
     station = 'S2'
     loss = @{ '1' = 480; '2' = 480 }
     message = @{
       from = 'Maintenance'
       channel = 'email'
       text = 'S2 reflow oven DOWN from Day 1 through Day 2.'
     }
   }
   Invoke-RestMethod 'http://127.0.0.1:8090/inject' -Method Post -ContentType 'application/json' -Body ($change | ConvertTo-Json -Depth 5)
   ```

4. In **Changes**, compare before and after runs, show the source notice, and read one changed order's risk explanation. A confirmation opened before the event should be superseded. Use the approver token to reject one practice draft or approve the latest revised draft. Rejection leaves the day unchanged. Approval in manual mode advances the day and shows the accepted runs separately.
5. Continue approving current drafts until `/clock` reports `finished: true`. Capture `/report` for cost components, on-time percentage and counts, open orders, and material shortage events and units.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8090/report' |
  ConvertTo-Json -Depth 10
```

The [automated rehearsal](../evaluation/handoff_rehearsal.py) exercises the real gateway and simulator processes with practice controls disabled. It observes scheduled practice changes and uses the approver endpoint as a test actor. It can run with a clean virtual environment.

```powershell
& .\.venv\Scripts\python.exe -B -m evaluation.handoff_rehearsal --output evaluation/handoff-rehearsal.json
```

## Live run on a supplied unseen scenario

Keep the release version fixed. Give the simulator the evaluator-supplied path without inspecting the contents or moving the file into the practice package. If an evaluator supplies a live URL instead, confirm its scenario identity and disabled controls with the operator and point `SIMULATOR_URL` at that instance.

For a local file, start an isolated simulator and planner using the commands above with the following simulator settings and a new journal path.

```powershell
$env:PYTHONUTF8 = '1'
$env:MODE = 'manual'
$env:ALLOW_RESET = '0'
$env:SCENARIO = (Resolve-Path -LiteralPath '<evaluator-supplied scenario.json>').Path
& .\.venv\Scripts\python.exe -B app/server.py
```

1. Capture the reported scenario name, day 1, clock mode, and initial briefing. Confirm disabled practice controls from startup configuration or the evaluator. Do not issue reset, inject, skip, or clock changes against the live run.
2. Show the initial plan and its dry-run evidence. Approve each reviewed revision with the approver role.
3. Observe changes announced by the supplied scenario or evaluator. Show the briefing change, revised plan, source evidence, and impact on materials, jobs, or machines. If the scenario emits no disruption, record that observation.
4. On the finished briefing, save `/report` with the scenario name, working-day count, total and component costs, on-time counts and percentage, shortage events and units, open orders, and any blocked or uncertain submissions. Mark results as live only for the supplied unseen scenario.

For an uncertain commit, leave the guard in place while checking the clock and latest briefing. Use `/resolve-commit` only after an operator independently verifies that the original write finished without being applied. Review a fresh revision before another approval.

## Windows Command Prompt

These steps match the sections above for `cmd.exe`. Open a new Command Prompt for each process. Environment variables set with `set` apply only to that window. Quote paths that contain spaces with the `set "NAME=value"` form.

### 1. Check running services

Check both ports before starting anything. Run one simulator and one planner per run.

```cmd
netstat -ano | findstr ":8090 :8091" | findstr LISTENING
```

No output means both ports are free. A line for a port means a service is already listening there. The last column is its process ID. To stop a service you started, press `Ctrl+C` in its window. A virtual environment `python.exe` starts a child interpreter, so one service can appear as two Python processes in Task Manager.

### 2. Select the project and interpreter

Run these lines in every new window. If the virtual environment is elsewhere, set `PY` to its `python.exe`, for example `%USERPROFILE%\.venv\Scripts\python.exe`. Run `pip` from the project directory so it finds `requirements.txt`.

```cmd
cd /d "<project directory>"
set "PY=.venv\Scripts\python.exe"
"%PY%" -m pip install -r requirements.txt
"%PY%" -B -m unittest discover -s tests
```

Expected test result: `Ran 43 tests` followed by `OK`. The simulator can print `ResourceWarning: unclosed file` for the scenario JSON. That warning does not affect the result.

### 3. Start the simulator

For practice, use the practice file and enable practice controls.

```cmd
set "PYTHONUTF8=1"
set "PORT=8090"
set "MODE=manual"
set "ALLOW_RESET=1"
set "SCENARIO=%CD%\scenarios\practice1.json"
"%PY%" -B app\server.py
```

For the unseen live run, disable practice controls and give the evaluator-supplied path. Do not open or copy the scenario file.

```cmd
set "PYTHONUTF8=1"
set "PORT=8090"
set "MODE=manual"
set "ALLOW_RESET=0"
set "SCENARIO=<evaluator-supplied scenario.json>"
if not exist "%SCENARIO%" echo Scenario file not found.
"%PY%" -B app\server.py
```

Expected startup output:

```text
 * Serving Flask app 'server'
 * Debug mode: off
 * Running on all addresses (0.0.0.0)
 * Running on http://127.0.0.1:8090
Press CTRL+C to quit
```

Flask also lists the machine's network address. The simulator listens on every interface, so block inbound port 8090 in Windows Firewall when other machines share the network.

### 4. Start the planner

Generate two tokens and store them in a password manager.

```cmd
"%PY%" -c "import secrets; print(secrets.token_urlsafe(32))"
"%PY%" -c "import secrets; print(secrets.token_urlsafe(32))"
cls
```

Paste each token at its prompt. `set /p` keeps the value in this window only. `cls` clears it from the screen.

```cmd
set /p "PLANNER_TOKEN=Planner token: "
set /p "APPROVER_TOKEN=Approver token: "
cls
set "SIMULATOR_URL=http://127.0.0.1:8090"
set "PLANNER_BIND=127.0.0.1"
set "PLANNER_PORT=8091"
set "PLANNER_ENABLE_MODEL=0"
```

Select the journal. For practice, use `%CD%\planner-state.sqlite3`. For the live run, use a new file and keep it until every submission is reconciled.

```cmd
set "PLANNER_STATE_DB=%CD%\planner-state-live.sqlite3"
if exist "%PLANNER_STATE_DB%" echo Journal already exists. Choose a new name unless it came from this run.
"%PY%" -B planner_service.py
```

Expected startup output. The latency varies. The planner does not print its address or tokens.

```text
 * Serving Flask app 'planner_service'
 * Debug mode: off
INFO replan_service draft_visible day=1 advisory=False fallback=False latency_ms=403.62
```

`ValueError: configure two distinct bearer tokens of at least 32 characters` means a token was missing, short, or the same for both roles. Set the tokens again and restart. The journal file created by the failed start has no submissions, so the same run can keep it.

### 5. Verify

In another window:

```cmd
curl -s http://127.0.0.1:8090/clock
curl -s -o NUL -w "%{http_code}\n" http://127.0.0.1:8091/draft
```

Expected output:

```text
{"day":1,"day_seconds":1800.0,"finished":false,"last_day":25,"mode":"manual","paused":false,"plan_submitted_today":false,"seconds_left_in_day":null}
401
```

`401` confirms that the planner rejects requests without a token. Open `http://127.0.0.1:8091/` and sign in. The header shows the simulator as live, the day, the clock mode and the role. The plan bar shows the draft revision and `Draft · awaiting approval`. Sign in with the planner token to review without approval controls. Approval in manual mode submits the plan and advances the simulator day.

### 6. Practice event and final report

Inject only on a practice simulator with `ALLOW_RESET=1`. A simulator with practice controls disabled returns HTTP 403.

```cmd
curl -s -X POST http://127.0.0.1:8090/inject -H "Content-Type: application/json" -d "{\"type\":\"breakdown\",\"station\":\"S2\",\"loss\":{\"1\":480,\"2\":480},\"message\":{\"from\":\"Maintenance\",\"channel\":\"email\",\"text\":\"S2 reflow oven DOWN from Day 1 through Day 2.\"}}"
```

When `/clock` reports `"finished":true`, save the report:

```cmd
curl -s http://127.0.0.1:8090/report > evaluation\live-report.json
```

The report contains `cost`, `kpi`, `scenario` and the total. Use a practice file name for practice runs.

## Nuxt service from Command Prompt

The Nuxt service needs three windows: the simulator, the Python planning engine and the Nuxt web service. Node.js 22.9 or newer is required. Replace `<project directory>` with the project folder.

### 1. One-time setup

```cmd
cd /d "<project directory>"
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
cd web
npm install
npm run build
cd ..
```

Expected: pip installs Flask, python-dotenv and langchain-openai. `npm run build` ends with `Build complete`.

### 2. Create .env

```cmd
copy .env.example .env
.venv\Scripts\python.exe -c "import secrets; [print(secrets.token_urlsafe(32)) for _ in range(4)]"
notepad .env
```

Paste the four printed values into `PLANNER_TOKEN`, `APPROVER_TOKEN`, `ENGINE_PLANNER_TOKEN` and `ENGINE_APPROVER_TOKEN`, one value each, then save. Store the planner and approver tokens in a password manager. Close the window that showed them, or run `cls`. For the unseen run, set `PLANNER_STATE_DB` to a new file name such as `planner-state-live.sqlite3`.

`.env` is ignored by Git, but a project folder inside OneDrive is synchronized to the cloud. To keep secrets out of the file, leave the four token lines empty in `.env` and enter them with `set /p "NAME=Prompt: "` in each window instead. A value set in the window takes precedence over `.env`.

### 3. Check ports

```cmd
netstat -ano | findstr ":8090 :8091 :8092" | findstr LISTENING
```

No output means the three ports are free.

### 4. Start the simulator

Use [the simulator steps](#3-start-the-simulator) from the Command Prompt section. The simulator does not read `.env`.

### 5. Start the planning engine

```cmd
cd /d "<project directory>"
.venv\Scripts\python.exe -B planning_engine.py
```

Expected output:

```text
 * Serving Flask app 'planner_service'
 * Debug mode: off
INFO replan_service draft_visible day=1 advisory=False fallback=False latency_ms=388.51
```

The engine listens on `127.0.0.1:8092` only and accepts only the engine tokens.

### 6. Start the Nuxt service

```cmd
cd /d "<project directory>\web"
npm start
```

Expected output:

```text
Listening on http://127.0.0.1:8091
```

`planner configuration error: set PLANNER_TOKEN to a secret of at least 32 characters without whitespace` means a token is missing, short or repeated. Fix `.env` and run `npm start` again. `../.env not found. Continuing without it.` means the tokens must come from the window.

### 7. Verify

```cmd
curl -s http://127.0.0.1:8090/clock
curl -s -o NUL -w "%{http_code}\n" http://127.0.0.1:8091/api/draft
curl -s -o NUL -w "%{http_code}\n" http://127.0.0.1:8092/draft
```

Expected output: the Day 1 clock JSON, then `401`, then `401`. Open `http://127.0.0.1:8091/` and sign in with the planner or approver token. Engine tokens are not accepted by the web page.

### 8. Stop

Press `Ctrl+C` in the Nuxt window, then the engine window, then the simulator window.

## Evaluation and cost inputs

The [evaluation report](../README.md#final-evaluation--9-december-2026) explains the paired practice runs and their limitations. The [raw simulator reports and token estimates](../evaluation/final-results.json) and [latency measurements](../evaluation/latency-results.json) are included. To regenerate comparison data, install the optional tokenizer and run:

```powershell
& .\.venv\Scripts\python.exe -m pip install tiktoken
& .\.venv\Scripts\python.exe -B -m evaluation.run_evaluation --output evaluation/final-results.json
& .\.venv\Scripts\python.exe -B -m evaluation.replan_benchmark
```
