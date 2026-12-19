# ollama-web

A lightweight personal web UI for Ollama that runs directly on your machine — no Docker or virtual machine required.

Use Ollama from your browser with streaming chat, web search and URL fetching, image, file, and PDF attachments, and MCP tool calling. It is designed for personal use when you want these capabilities in a small host-OS setup without deploying a large, complex AI platform.

<img src="./docs/capture.gif" width="100%" alt="Screenshot of the chat" />

## Highlights

- Streaming chat with Ollama models
- Web search and URL fetching
- Image, file, and PDF attachments
- MCP tools via stdio and Streamable HTTP
- Runs directly on the host OS — no Docker or VM required
- Local conversation and attachment storage
- PIN authentication, CSRF protection, CSP, and SSRF protection
- Japanese and English UI

## Requirements

- Python 3.14+ (standard CPython; Windows/Linux tested on 3.14 and 3.15)
- Ollama must be running
- `uv` recommended

By default, the Ollama API is accessed at `http://127.0.0.1:11434`.

## Installation

```bash
uv venv --python 3.14 .venv
uv pip install -e ".[dev]" -p .venv
```

To install only production dependencies:

```bash
uv venv --python 3.14 .venv
uv pip install -e . -p .venv
```

### Upgrading from Python 3.13 or earlier

Stop the application and back up the directory selected by `OLLAMA_WEB_DATA_DIR`
(default: `data`), including conversations, attachments, `settings.json`, and
`mcpServers.json`. Keep your PIN/secret and other environment settings.
Create a fresh environment instead of reusing the old one:

```bash
uv venv --python 3.14 .venv-314
uv pip install -e . --python .venv-314
uv run --python .venv-314 --no-project ollama-web
```

Python 3.15 can be used in the same way. Keep `OLLAMA_WEB_DATA_DIR` pointing to
the backed-up existing data; no data format migration is needed. If an MCP server
uses the previous environment's Python, update both its absolute `command` path
and `OLLAMA_WEB_MCP_STDIO_ALLOWLIST`. Check login, conversation reload, attachments,
streaming chat, and MCP calls after restarting. Switching back to an old release
also restores its vulnerable dependencies; prefer fixing the updated environment.
See the [compatibility and validation report](docs/python314-security-validation.md).

## Usage

For local PC use only:

```bash
ollama-web
```

If `OLLAMA_WEB_PIN` is not set, a random PIN will be printed to the console on startup. Open `http://127.0.0.1:8000` in your browser and log in with that PIN.

To access from another device on the LAN, such as a smartphone:

```bash
OLLAMA_WEB_PIN=123456 OLLAMA_WEB_HOST=0.0.0.0 ollama-web
```

In PowerShell, set the variables as follows:

```powershell
$env:OLLAMA_WEB_PIN = "123456"
$env:OLLAMA_WEB_HOST = "0.0.0.0"
ollama-web
```

## Configuration

| Environment variable | Default | Description |
| --- | --- | --- |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Target Ollama API |
| `OLLAMA_API_KEY` | unset | Key for Ollama Web Search, Web Fetch, and direct cloud inference |
| `OLLAMA_WEB_MODEL` | `llama3.2` | Default model to select |
| `OLLAMA_WEB_HOST` | `127.0.0.1` | Host the web UI listens on |
| `OLLAMA_WEB_PORT` | `8000` | Port the web UI listens on |
| `OLLAMA_WEB_DATA_DIR` | `data` | Directory for sessions and attachments |
| `OLLAMA_WEB_MAX_UPLOAD_MB` | `20` | Maximum upload file size in MB |
| `OLLAMA_WEB_PIN` | Generated automatically on startup | PIN for login |
| `OLLAMA_WEB_SECRET_KEY` | Generated automatically on startup | Cookie signing key |
| `OLLAMA_WEB_ALLOWED_ORIGINS` | Not set | Comma-separated list of allowed CORS origins |
| `OLLAMA_WEB_MCP_STDIO_ALLOWLIST` | Not set | Comma-separated absolute paths of executable files allowed for stdio MCP |
| `OLLAMA_WEB_MCP_HTTPS_ALLOWLIST` | Not set | Comma-separated hostnames allowed for remote HTTPS MCP connections |
| `OLLAMA_WEB_LANGUAGE` | `ja` | Display language for the UI and LLM prompts (`ja` or `en`) |
| `OLLAMA_WEB_SEARCH_REGION` | `auto` | Search region: `auto`, `us-en`, or `jp-jp`. Auto selects Japan for queries containing kana, otherwise the US. |

Search uses ddgs with `backend="auto"`. Region is selected internally; the LLM tool
still accepts only `query` and `max_results`. Detection normalizes half-width kana
and ignores URLs and `site:`/`filetype:` tokens, without rewriting the search query.
Kanji-only queries use `us-en`; set `jp-jp` to prefer Japan for every query. This
setting is independent of the UI language and takes effect after restarting the app.
Invalid values stop startup with a configuration error.

Search summaries omit malformed URLs and known Bing ad links, and represent missing
or URL-only titles as an empty string while keeping the URL and snippet. Filtering
can reduce the result count; it does not trigger extra requests. Provider failures
remain tool errors.

### Multilingual Support

UI text and LLM prompts are managed by JSON files in `src/ollama_web/i18n/messages/` and `src/ollama_web/prompts/`, respectively. The default is Japanese (`ja`). To add a new language, create `{lang}.json` in the same directories and set `OLLAMA_WEB_LANGUAGE` to that language code.

### General Settings

You can change the display language, system prompt, and Ollama generation options from "General Settings" at the bottom of the left pane in the browser. Settings are saved to `OLLAMA_WEB_DATA_DIR/settings.json` and shared across all sessions that use this data directory.

- **Tool Settings** has independent switches for Ollama Web Search and Ollama Web Fetch. The defaults are DDGS search and built-in page scraping. Ollama receives search terms or the public page URL. File search uses the selected search provider and keeps the app's downloader for original files such as PDFs and CSVs.
- **Ollama Settings** accepts `https://ollama.com` for direct cloud inference, which sends chat content and supported attachments to Ollama. A blank endpoint uses `OLLAMA_HOST` or the local default. Configure custom remote endpoints through the server's `OLLAMA_HOST`.
- Set `OLLAMA_API_KEY` in the startup environment to use a key across restarts. A key registered in the browser overrides it until restart or until you clear the override. The key is only sent to Ollama's official HTTPS origin.

The saved display language takes precedence over `OLLAMA_WEB_LANGUAGE`. The system prompt is appended after the built-in tool prompt. Empty detailed options and the random seed in random mode are not sent to Ollama.

### MCP Server Configuration

MCP server connections are described in `data/mcpServers.json`. You can also edit and save them from "MCP Settings" at the bottom of the left pane in the browser.

MCP is a feature that exposes tools from external programs or external servers to the LLM. For security, there are restrictions on which servers can be registered and which tools can be executed automatically.

#### Using stdio MCP

stdio MCP cannot be started by default. Register the absolute path of the executable specified in `command` in `OLLAMA_WEB_MCP_STDIO_ALLOWLIST` first.

PowerShell example:

```powershell
$env:OLLAMA_WEB_MCP_STDIO_ALLOWLIST = "C:\Users\you\src\python\ollama-web\.venv\Scripts\python.exe"
ollama-web
```

Example `mcpServers.json`:

```json
{
  "mcpServers": {
    "calc": {
      "command": "C:\\Users\\you\\src\\python\\ollama-web\\.venv\\Scripts\\python.exe",
      "args": ["scripts/calc_server.py"]
    }
  }
}
```

What should be allowed in `OLLAMA_WEB_MCP_STDIO_ALLOWLIST` is the executable in `command`, not the script passed in `args`. For example, when launching `scripts/my_server.py` with `python.exe`, register the absolute path of `python.exe` in the allowlist.

When `cwd` is not specified, the working directory is the path from which ollama-web was launched.

#### Using Streamable HTTP MCP

Local HTTP MCP is allowed only for `http://127.0.0.1` or `http://localhost`.

```json
{
  "mcpServers": {
    "remote_calc": {
      "url": "http://127.0.0.1:9000/mcp",
      "headers": {
        "Authorization": "Bearer optional-token"
      },
      "timeout": 30
    }
  }
}
```

For remote HTTPS MCP, register the destination hostname in `OLLAMA_WEB_MCP_HTTPS_ALLOWLIST`.

```powershell
$env:OLLAMA_WEB_MCP_HTTPS_ALLOWLIST = "mcp.example.com"
ollama-web
```

```json
{
  "mcpServers": {
    "remote_calc": {
      "url": "https://mcp.example.com/mcp",
      "headers": {
        "Authorization": "Bearer optional-token"
      }
    }
  }
}
```

Plain HTTP remote servers, private IPs, and metadata IPs are rejected.

#### MCP Tool Names and Handling of Secrets

Server names and tool names may only contain alphanumeric characters, `_`, and `-`. `__` is reserved as an internal namespace separator and cannot be used.

In GET responses from the MCP settings API, secret-like values in `env` / `headers` are masked as `***`. Tool execution results and errors are also quarantined as untrusted data before being passed to the LLM.

When an MCP tool returns an image or audio item, its base64 payload is separated from the text result, checked against size and MIME allowlists, and stored in the session. Images are sent only to models that explicitly advertise vision support; other models receive a fixed localized notice. Audio bytes are never sent to Ollama, regardless of model capabilities, and are played in the chat through a same-origin URL and an `<audio controls>` element. MCP `annotations.audience` is honored.

The built-in `web_search`, `scrape_url`, and `search_and_fetch` tools are text-only. Search results do not trigger image downloads, and the latter two tools reject image, audio, and video responses. See [Multimedia processing design](docs/multimedia.md) for the boundaries and rationale.

Ask the assistant to find a file from the current chat by name, reopen a saved image, or read a public file URL. The `attachments` tool saves URL originals once per session and reads document continuations from local storage. Vision-capable models can receive images. Audio and binary originals can be passed to compatible MCP tools when the receiving server's attachment permissions allow it.

Example MCP servers for testing are provided under `scripts/`.

```bash
# Launch in stdio mode
python scripts/calc_server.py

# Launch in Streamable HTTP mode (default port 9000)
python scripts/calc_server.py streamable-http

# Launch with an explicit port (avoid colliding with ollama-web on 8000)
python scripts/calc_server.py streamable-http 9001
```

Supported parameters:

| Transport | Required | Optional |
| --- | --- | --- |
| stdio | `command` | `args`, `env`, `cwd`, `encoding`, `encoding_error_handler` |
| Streamable HTTP | `url` | `headers`, `timeout`, `sse_read_timeout`, `terminate_on_close` |


### Security Notes

- The default listen host is `127.0.0.1`. Set `OLLAMA_WEB_HOST=0.0.0.0` only when exposing to the LAN.
- When `OLLAMA_WEB_PIN` is not set, the PIN changes on each startup. Set a fixed value for continued use.
- CORS is disabled by default. Set `OLLAMA_WEB_ALLOWED_ORIGINS` only when the API needs to be called from an external origin.
- Web fetching tools reject access to localhost / private IPs / metadata IPs.
- MCP stdio transport is rejected when the allowlist is not configured.

## Development

```bash
# Unit and integration tests
pytest -m "not ui"

# UI tests (real Chromium, local Ollama/MCP stand-ins)
playwright install chromium
pytest -m ui

# Lint
ruff check .

# Type check
mypy src/
```

This repository keeps pytest, ruff, and mypy configurations in `pyproject.toml`.

Tool calls have no fixed count, round, or character limit. Built-in and MCP tools share a
tool retrieval cutoff (80% by default), configurable under General Settings → Tool Settings.
The cutoff checks full input usage to stop additional retrieval; it never blocks ordinary
answers or the final answer after retrieval stops. Per-call result sizes are adjusted
automatically and Ollama measurements correct usage estimates.
See [tool retrieval cutoff](docs/tools-schema.md#ツール取得の停止ラインと設定) for capacity resolution and limitations.
A chat continues on the WebUI server when you switch conversations, close the
browser, or lose connectivity. Reopen the conversation to see its progress or
saved answer. Each conversation runs one chat at a time.
Stop ends the chat job and its local worker and owned stdio processes, keeping
the answer received so far. Work already accepted by an external server may
continue. Restarting the WebUI server interrupts running chats.
See [tool result handling](docs/tools-schema.md) for details.
Set `OLLAMA_WEB_LIVE_MODEL` to an installed model to include live Ollama tests.


## Formula editor

Click **ƒx** to the left of the message input. Use a physical keyboard or the
**Math keyboard** to edit fractions, powers, subscripts, roots, Greek letters,
integrals and sums. **Keyboard** switches between 13 pages: frequently used keys,
lowercase/uppercase English and Greek letters, comparisons, functions, calculus,
sets, logic, geometry, statistics and brackets. You can enter variables entirely
with touch keys. The **123 / abc / ABC / αβ** buttons switch common keyboards with
one tap. Every page includes cursor movement, deletion, next placeholder,
undo and redo. Choose **Inline** or **Separate line**, check the KaTeX preview,
then **Insert**. The formula replaces the selection captured when opening the editor;
otherwise it is inserted at the cursor. Escape or **Cancel** keeps the draft.
Enter never sends a message from the editor. The message input remains plain text:
formulas use `$…$` or `$$…$$`, and copying/history preserve that LaTeX text.

Formula input is limited to 2048 UTF-16 code units and 32 brace levels. Unsupported
commands (including links, HTML, images, user macros and dimensions) are rejected;
such formulas in messages remain text. Assets are bundled locally; there is no CDN
fallback. If loading fails, cancel the editor and continue using the message input.
Handwriting, calculation, graphs and click-to-reedit sent formulas are outside scope.
See [design and verification](docs/matheditor.md) for limits, security, test commands
and outstanding iOS Safari / Android Chrome physical-device checks.

## License

SPDX-License-Identifier: MIT

This project is licensed under the MIT License.  
See [LICENSE](LICENSE) for the full text.

Third-party libraries bundled with or depended upon by this project are listed in
[THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt).
