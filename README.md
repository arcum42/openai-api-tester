# OpenAI API Tester

A small desktop GUI to test **OpenAI-compatible model sources** (OpenAI, Ollama,
LM Studio, vLLM, TGI, etc.) and see what models they offer.

## Features

- Enter a source's **base URL** and an **API key**, or point at an **environment
  variable** that holds the key (the key is resolved at test time and never
  written to disk).
- **Test connection**: `GET /models` with latency, HTTP status and a per-model
  listing (id, owner, created date). `/v1/models` is tried automatically when
  the plain path returns 404.
- **Test chat** (optional): sends a 1-token `chat/completions` probe to the
  first listed model.
- **Saved sources**: create/save/edit/delete a list of URL + key combinations;
  last-test status is stored per source and shown in the list.
- **Activity log**: timestamped in-GUI log of every test (also appended to
  `~/.config/openai-api-tester/history.log`, truncated to ~256 KB).
- Status indicator in the header: idle / testing / healthy / error.

## Requirements

- Python 3.10+ (tested on 3.14) with **Tkinter** (`python3-tk` on Debian/Ubuntu)
  and **requests** (`pip install -r requirements.txt`).

## Running

```bash
python3 run.py          # or: python3 -m openai_api_tester
```

## Usage

1. Fill in **Name**, **Base URL** (e.g. `https://api.example.com/v1`), and the
   **API key** source. Keys are stored in
   `~/.config/openai-api-tester/sources.json` with `chmod 600`; prefer the
   **env var** mode to keep keys off disk entirely.
2. Press **Save new** to add the source to the saved list (later, **Update**).
3. Select a source (or just fill the form) and press **Test connection**.
   Use **Test chat (optional)** for a full generation probe.
4. Reviews: the models are shown in the **Models** pane and every step is
   appended to the **Activity log**. `Ctrl+L` clears the log.

Note: the app never makes network calls except `GET /models` / `POST
/chat/completions` against the URL you give it.

## Data storage

| File | Purpose |
|------|---------|
| `~/.config/openai-api-tester/sources.json` | saved sources (600 perms, plaintext keys in direct mode) |
| `~/.config/openai-api-tester/history.log` | timestamped activity log (capped) |

Use the **Open config folder** button to open the directory in your file
manager.

## Security notes

- Plaintext API keys (direct mode) live in `sources.json`. Protect it with
  standard OS file permissions; the file is chmod 600.
- Prefer the **env var** mode: `OPENAI_API_KEY`, `MY_PROVIDER_KEY`, … — the
  key is read from the process environment at test time and never persisted.
- Test results/logs never contain the API key; only the key mode is logged.

## Layout

```
run.py                       # launcher
openai_api_tester/
  __init__.py
  __main__.py                # python3 -m openai_api_tester
  api.py                     # /models + /chat/completions probes
  storage.py                # saved-source persistence + validation
  gui.py                    # Tkinter UI
requirements.txt
README.md
```
