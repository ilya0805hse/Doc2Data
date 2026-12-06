# DocToData local HTTP API

Start DocToData using the [README](README.md#run). The API and browser use the same local server at `http://127.0.0.1:8000`. Set `PORT` before startup to use a different port.

- The server binds to loopback and has no client authentication. Use it from the same machine. Model provider credentials are configured separately in DocToData.
- Send POST bodies as JSON with `Content-Type: application/json`. If a POST includes an `Origin` header, it must match the request's host and port. Command-line clients can omit it.
- Responses are JSON except for original PDF and workflow export downloads. Errors generally have an `error` string. Validation errors usually return HTTP 400, an invalid origin returns 403, and POSTs without a JSON content type return 415.
- Upload file bytes as a standard base64 string in `data`, without a data URL prefix. Document and text-source uploads are limited to 25 MiB per file before encoding.
- Pass `workspace_id` explicitly wherever accepted. Workspace-scoped GET routes that accept this parameter default to `workspace-default` (Personal workspace).
- Poll jobs with a delay and a deadline. An HTTP success can mean the job was accepted or its status was retrieved. Inspect the returned `status` for the outcome. A client polling timeout leaves the server job running. The API has no streaming or webhook endpoints.

## Quick start

Start the server and configure a tool-capable model in **Model providers**. For a smoke test, use a running loopback Ollama instance and its installed model. Save this example as `extract_example.py` and run `python3 extract_example.py` in another terminal. It uses only Python's standard library and creates a workspace with a synthetic document and a run you can inspect in the UI.

```python
import base64
import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

base_url = f"http://127.0.0.1:{os.environ.get('PORT', '8000')}"
client = build_opener(ProxyHandler({}))


def api(path, body=None):
    if body is None:
        request = Request(base_url + path)
    else:
        request = Request(
            base_url + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    try:
        with client.open(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        with error:
            detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} returned HTTP {error.code} — {detail}") from error


def wait_for(path, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = api(path)
        if job["status"] == "complete":
            return job
        if job["status"] != "running":
            detail = job.get("error") or job.get("detail") or job["status"]
            raise RuntimeError(f"{path} — {detail}")
        time.sleep(0.5)
    raise TimeoutError(f"Timed out polling {path}")


workspace_id = api("/api/workspaces", {"name": "API example"})["id"]
session_id = api("/api/sessions", {
    "workspace_id": workspace_id,
    "title": "Invoice extraction",
})["id"]
upload_id = api("/api/documents", {
    "workspace_id": workspace_id,
    "name": "invoice.txt",
    "data": base64.b64encode(b"Vendor: Example Supplies\nInvoice total: USD 120.00\n").decode("ascii"),
})["upload_id"]
query = urlencode({"workspace_id": workspace_id})
document = wait_for(f"/api/uploads/{upload_id}?{query}", timeout=60)

run_id = api("/api/runs", {
    "session_id": session_id,
    "document_ids": [document["document_id"]],
    "prompt": "Extract the vendor and invoice total. Keep the currency.",
    "processing_mode": "text",
    "output_mode": "strict",
    "output_template": {"columns": ["Vendor", "Invoice total"], "rows": []},
})["id"]
result = wait_for(f"/api/runs/{run_id}", timeout=630)["result"]
print(json.dumps(result, indent=2, ensure_ascii=False))
```

### Confirming remote providers

`POST /api/runs` and `POST /api/text-workflows/run` can return HTTP 409 with `{"error":"…","remote_targets":[…]}` before starting work. Each target identifies the `kind`, `provider`, `name`, `model`, and `endpoint`. Show the targets to the person approving the transfer. After approval, resend the original request body with `confirmed_remote_targets` set to the exact returned list. If the configuration changes and the server returns a different list, review and approve that list before resubmitting. The quick start surfaces the 409 as an error so it can be reviewed.

## AI Mode

### Workspaces, sessions, and documents

In the tables below, query parameters follow `?`. The Inputs column lists JSON fields for POSTs. Braces in paths stand for IDs.

| Method and path | Inputs and response |
| --- | --- |
| `GET /api/workspaces` | Lists active workspaces. Pass `?deleted=1` for deleted workspaces. |
| `POST /api/workspaces` | `name` → `{id}`. |
| `POST /api/workspaces/{action}` | `rename` takes `id, name`. `pin` takes `id, pinned` (boolean). `delete` and `restore` take `id`. Returns `{ok:true}`. |
| `GET /api/sessions?workspace_id=…` | Lists active sessions. |
| `POST /api/sessions` | `workspace_id`, optional `title` → `{id}`. |
| `POST /api/sessions/{action}` | `rename` takes `id, title`. `pin` takes `id, pinned` (boolean). `delete` takes `id`. Returns `{ok:true}`. |
| `GET /api/documents?workspace_id=…` | Lists indexed documents and their metadata. |
| `POST /api/documents` | `workspace_id, name, data` → HTTP 202 and `{upload_id}`. Supports PDF, DOCX, XLSX, XLS, CSV, TXT, MD, PNG, JPG, and JPEG. Use UTF-8 for CSV, TXT, and Markdown. |
| `GET /api/uploads/{upload_id}?workspace_id=…` | Returns `status` (`running`, `complete`, or `error`), progress in `detail`, and `document_id` on successful single-file indexing. A failed job can include `error`. |
| `GET /api/documents/{document_id}` | Returns document metadata and indexed `chunks`. |
| `POST /api/documents/{action}` | All actions take `workspace_id, id`. `rename` also takes `name`. `pin` also takes `pinned` (boolean). `delete` hides the document from new runs. Returns `{ok:true}`. |

### Runs and results

| Method and path | Inputs and response |
| --- | --- |
| `POST /api/runs` | `session_id, document_ids, prompt` plus options below → HTTP 200 and `{id}`. |
| `GET /api/runs/{id}` | Returns `status`, activity in `events`, completed `result`, or failure details in `error`. |
| `GET /api/runs` | Pass `?session_id=…` for that session's history, or `?workspace_id=…` for up to 100 recent runs across its active sessions. |
| `POST /api/runs/cancel` | `id` → `{ok:true}`. Cancellation is a request. Poll for the outcome. A stopped run is reported as `error` with a stop message. |

Select at least one indexed document from the session's workspace. Each session can have one running extraction. Run statuses are `running`, `complete`, and `error`.

- `processing_mode` defaults to `auto`, which allows relevant vision inspection if configured. `text` uses indexed native text and OCR, and excludes vision observations and previous turns. `manual` requires a configured vision model and 1 to 30 selections in `visual_selections`. Look up `asset_id` with `POST /api/visual/list`. Each selection contains `document_id`, `asset_id`, and optionally `crop` with normalized `x, y, width, height` in the displayed image orientation. Omit the crop to inspect the whole asset.
- `output_mode` defaults to `mixed`. It returns a structured table and lets the model append rows or columns to a supplied template. `strict` requires a template and fixes the columns and any predefined rows. `vibing` returns a prose `answer` and its source references.
- `output_template` is an object containing `columns` and `rows`. Use unique string headers, strings for fixed cells, and `null` for cells to extract. Use `rows: []` to let the model create rows. Templates support up to 40 columns and 200 predefined rows. A valid template allows the prompt to be omitted.
- `POST /api/output-template/import` accepts `name, data` for a UTF-8 CSV or XLSX up to 2 MiB. It returns `{grid}` from the CSV or first worksheet. Choose a header row and build the template from the returned grid.

Structured results contain `columns`, `rows`, `references`, and a `summary`. Each row's `values` and `cell_references` arrays align with the columns. Resolve citation IDs through the result's `references` object to obtain source text and document locations. A missing value is `null`. Fixed template cells use empty citation lists. Older stored results may contain row-level `references` only. The API returns JSON, which the UI also uses to generate CSV downloads.

### Evidence

| Method and path | Inputs and response |
| --- | --- |
| `GET /api/originals/{document_id}` | Returns retained original PDF bytes as `application/pdf`. |
| `POST /api/pdf/source` | `document_id`, optional `chunk_id, page, values`. Page numbers are one-based and default to the cited page, or page 1 without a citation. Returns a PNG data URL, image dimensions, normalized boxes and `highlight_kind` (`value`, `passage`, or `none`). If the original is unavailable, returns `{missing_original:true}`. |
| `POST /api/pdf/attach` | `document_id, data` → `{ok:true}` when the PDF matches the indexed text of the retained record. |
| `POST /api/visual/list` | `workspace_id, document_ids` → visual assets with IDs, locations, and context. |
| `POST /api/visual/source` | `workspace_id, document_id, asset_id`, optional `crop` → PNG data URL, dimensions, and location. Supply `source_type: "ocr"` and `passage` to request matching OCR boxes for an uncropped asset. |

## Text Extraction workflows

Upload sources separately from AI Mode. Create a workflow from the returned source IDs, run it, then poll the workspace workflow list and find the workflow by ID. A run can use a new `source_ids` selection or reuse its saved selection. Each successfully converted source produces its own export.

| Method and path | Inputs and response |
| --- | --- |
| `POST /api/text-sources` | `workspace_id, name, data` → HTTP 201 and `{id}`. Supports PDF, PNG, JPG, JPEG, BMP, DOCX, XLSX, XLS, CSV, and TXT. Office and text inputs require LibreOffice (`soffice`). |
| `POST /api/text-sources/remove` | `workspace_id, source_id` → `{ok:true}`. |
| `POST /api/text-workflows` | `workspace_id, source_ids` → HTTP 201 and `{id}`. |
| `POST /api/text-workflows/run` | `workspace_id, id, method, format`, optional `source_ids` and method-specific fields below → HTTP 202 and `{id}`. |
| `GET /api/text-workflows?workspace_id=…` | Returns `sources`, `workflows`, and `exports`. Workflow records include `status`, page and file progress, and `error`. |
| `POST /api/text-workflows/{action}` | `rename` takes `workspace_id, id, title`. `stop` and `delete` take `workspace_id, id`. Returns `{ok:true}`. |
| `GET /api/text-workflows/download/{export_id}?workspace_id=…` | Downloads export bytes with a filename in `Content-Disposition`. |
| `POST /api/text-workflows/import-export` | `workspace_id, target_workspace_id, export_id` → HTTP 202 and `{upload_id}`. |
| `POST /api/text-workflows/import-selected` | `workspace_id, target_workspace_id, export_ids` → HTTP 202 and `{upload_id}`. Poll the upload with the **target** workspace ID for either import. For a batch, list documents in the target workspace to find the imported IDs. |

`method` is `ocr` or `llm`. `format` is `pdf`, `docx`, `md`, or `txt`. For OCR, pass `languages` such as `eng+rus` or use the saved defaults. For `llm`, provide a saved `provider` ID and a `model` name. PDF exports always use local conversion with the original text layer or Tesseract for scanned pages. Other LLM formats send page images to the configured endpoint.

To convert a workflow's saved sources to plain text using English OCR, send this body to `POST /api/text-workflows/run` with your workspace and workflow IDs.

```json
{
  "workspace_id": "workspace-default",
  "id": "<workflow_id>",
  "method": "ocr",
  "format": "txt",
  "languages": "eng"
}
```

Workflow statuses are `draft`, `running`, `stopping`, `stopped`, `complete`, and `error`. A stopped run or a run with a per-file error can still have completed exports. Filter the workspace's `exports` by `workflow_id`. Exports from earlier runs of the same workflow remain listed, so compare export IDs before and after a run when tracking new files.

## Settings and models

| Method and path | Inputs and response |
| --- | --- |
| `GET /api/settings` | Returns active provider and saved profiles, plus vision and OCR settings. Each profile reports `key_set` without disclosing the key. When the active extraction model is unconfigured or unavailable in Ollama, `model_error` gives the reason. |
| `POST /api/settings` | Saves and activates the profile identified by `provider`. Use `provider: "new"` with `name, protocol, base_url, model` to add a custom profile. Ollama accepts an installed model or an empty model to save the connection before choosing one. Returns `{ok:true}`. |
| `POST /api/models` | `provider`, optional draft connection fields (`name, protocol, base_url, api_key`) and `image_input: true` → model names without saving the draft. |
| `GET /api/models` | Lists Ollama models from the saved Ollama URL or an explicit `?base_url=…`. |
| `GET /api/ocr` | Returns local Tesseract availability, installed language codes, and a diagnostic message. |
| `POST /api/text-models` | `provider` (saved Ollama profile) → `ocr`, `vision`, and `downloadable` model lists. |
| `POST /api/text-models/manage` | `provider` → `installed` model names and `storage` with `location` and `paths`. If Ollama cannot list installed models, the response includes `error` and still reports storage information. |
| `POST /api/text-models/pull` | `provider, model` from the download catalog → updated inventory after the pull finishes, or `{cancelled:true}` if cancelled. |
| `POST /api/text-models/pull-status` | `provider, model` → `{completed,total,cancelling}` while the pull is active, or `{}` when idle. Poll in parallel with the pull request. |
| `POST /api/text-models/cancel` | `provider, model` → `{cancelled:true}` when a DocToData pull was marked for cancellation, or `{cancelled:false}` when there was no active pull to cancel. |
| `POST /api/text-models/remove` | `provider, base_url, model` → `{ok:true}` after Ollama removes the installed model. Pass the saved URL exactly as returned by `GET /api/settings`. |

Model endpoints use the saved Ollama profile. When provided, `base_url` must match that profile to prevent an operation from targeting a different server after a settings change. Cancellation disconnects DocToData's pull from Ollama. Ollama can retain partial data for reuse. Removing an installed model leaves any DocToData settings that reference it in place.

Supported profile protocols are `ollama`, `openai`, and `anthropic`. Use a base URL without the final request path. To change only the active model, send `{"provider":"ollama","model":"qwen3:8b"}` with the appropriate provider ID and installed model. Optional settings include `ocr_enabled` (boolean), `ocr_languages`, `vision_provider`, and `vision_model`. An empty `vision_provider` disables vision. A blank `api_key` preserves the stored key. Set `clear_key: true` to remove it from SQLite. Environment credentials can still apply as described in the [README](README.md#provider-list-and-custom-connections).
