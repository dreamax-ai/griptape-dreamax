# DreamAX Nodes for Griptape

English · [한국어](README_KR.md)

Version: **1.0.0**. License: [MIT](LICENSE).

Two Griptape Nodes for DreamAX image and video generation. Node development follows the
[official Griptape Node Development Guide](https://github.com/griptape-ai/griptape-nodes-node-development-guide/blob/main/node-development-guide-v3.md).

## DreamAX node workflow example

![DreamAX node workflow example in Griptape](docs/images/dreamax-node-workflow.png)

## Features

- One image node and one video node with searchable, name-based model selection.
- Resolution, aspect ratio, duration, frame rate, and other controls generated from model schemas.
- Generation Count selects 1–5 independent parallel jobs; model count fields stay at 1 per job.
- Schema-based reference media types, counts, and roles. Text-only models reject reference inputs.
- Automatic catalog loading, with refresh icons beside Model and Project.
- Project, Board, and assigned Task selection by name.
- Typed image/video previews and native output file settings.
- Asynchronous job polling, success/failure routing, and authenticated result downloads.

## Installation

Development is tested with Python 3.12 and Griptape Nodes Engine 0.101.0.
The package supports Python 3.12–3.13; the manifest declares Engine 0.101.0.
Later engine versions require compatibility testing.

### Register the library

1. Clone or download [dreamax-ai/griptape-dreamax](https://github.com/dreamax-ai/griptape-dreamax).
2. In Griptape Nodes Settings → Libraries to Register, add the absolute path to
   `griptape-nodes-library.json`.
3. Restart or reload the engine, then find both nodes in the DreamAX library.

```text
git clone https://github.com/dreamax-ai/griptape-dreamax.git
```

For a downloaded source ZIP, extract it and register its `griptape-nodes-library.json`.
The wheel alone does not register a node library.

Runtime dependencies are declared in the library manifest for engine-managed installation.

### Development environment

```powershell
cd path/to/griptape-dreamax
uv sync --locked
```

This installs the pinned development engine and test tools. It does not register the library.

## Authentication

Register `DREAMAX_API_KEY` in Settings → API Keys & Secrets, using this exact spelling.
The engine process's `DREAMAX_API_KEY` environment variable takes precedence over SecretsManager.

The node API server is fixed to `https://dreamax.ai`. API keys are not node parameters and
must not be committed to Git. `.env.example` documents the required environment variable; this library does not load `.env` automatically. Set the variable in the engine process environment or register it in SecretsManager.

## Getting started

1. Add DreamAX Image Generation or DreamAX Video Generation.
2. Select a model by name. Catalogs load automatically when credentials are available.
3. Optionally choose Project, Board, and Task. Only tasks assigned to the API key user appear.
4. Enter a prompt and set the available model-specific controls (without a Generation Options group).
5. Add items to Input Images and connect image outputs to the item sockets. Video models show Input Videos or Input Media when appropriate. Select a reference role when offered.
6. Set `output_file`, run the node, and view the result in Preview.
7. Connect `image`/`video` for one result, or `images`/`videos` for the full result list.

Changing Project refreshes its dependent catalogs and models. Changing Board refreshes
the project child catalogs. Use the Model or Project refresh icon to retry failed catalog
requests or pick up server-side changes.

## Parameters

### Visible controls

| Parameter | Purpose |
| --- | --- |
| `model` | Model name in the UI; the matching model ID is sent to the API. |
| `generation_count` | Generation Count dropdown, 1–5 independent jobs (default 1), even when the model allows only one output per request. |
| `prompt` | Multiline prompt input. Maximum 40,000 characters, further restricted by the model. |
| Model-specific controls | Ungrouped typed controls from `input_schema`; names, defaults, choices, and limits vary by model. |
| Input Images (`references`) | Expandable input list. Item sockets and maximum count follow the model schema; video-only/mixed models show Input Videos/Input Media. Models with `input_count=0` disable inputs. |
| `reference_role` | Optional role selector; hidden when no roles are available or references are disabled. |
| Project / Board / Task | Optional destination selectors grouped under Project. |
| `timeout` | Generation and result-download wait limit in seconds; default 1,800, range 1–86,400. |
| Preview | First image/video result, using a native typed Griptape media parameter. |
| `output_file` | Native ProjectFileParameter destination and FileOutputSettings controls. |

Optional width/height schema fields are omitted in favor of resolution and aspect-ratio controls.
Dimensions explicitly required by a model are retained.

### Hidden compatibility and diagnostic fields

| Parameter | Purpose |
| --- | --- |
| `model_schema` | Selected input/reference schemas. |
| `model_parameters` | Manual API `params` overrides. Model count fields are always normalized to 1 per job. |
| `idempotency_key` | Optional key for safe submission retries. |
| `resume_job_id` | Poll an existing job without submitting a new generation. |
| `resume_job_ids` | Poll up to five distinct job IDs; cannot be combined with `resume_job_id`. |
| `generation_ids` / `generation_jobs` | Ordered job IDs and per-job status, submission keys, errors, and saved media. |
| `provider_response` | Redacted provider response. |
| `idempotency_key_used` | Submission key used for this execution. |
| `media_urls` | Result URLs, duplicating the artifact outputs. |

These fields remain available to workflow/programmatic integrations; they are hidden, not removed.
The library does not provide a dedicated advanced-settings toggle or recovery button.

### Outputs

Image nodes return `image` and `images`; video nodes return `video` and `videos`.
Both provide `generation_id`, `generation_status`, diagnostic fields, and the native
`was_successful`/`result_details` status outputs. Control flow routes through Succeeded or Failed.

## References and output files

DreamAX artifacts with a media ID use `references/from-media`. Other supported artifacts
are uploaded through `presign → PUT → confirm`. Existing `reference_id`/`media_id` objects
are also accepted. Unsupported counts, roles, or media types are rejected before submission.

Jobs are polled by job ID. Results with a media ID are downloaded through the authenticated
media download API, saved using ProjectFileParameter, and exposed through engine download URLs.
Images are downloaded as PNG; video downloads support MP4, MOV, and WebM.
Signed storage redirects do not receive the API key.

Legacy results without media IDs retain their returned URLs rather than using local output-file storage.

## Troubleshooting and limits

- Missing key: register `DREAMAX_API_KEY` in the engine environment or SecretsManager.
- Missing model/options: refresh Model; schema controls depend on the server's live catalog.
- Empty Task list: only tasks assigned to the current membership are included.
- Reference rejected: check the selected model's input/reference schemas.
- Timeout: the default wait is 30 minutes. Reference preparation/upload occurs before this timer.
  A timeout stops client waiting; it does not cancel the server job.
- Completed job without usable media: polling allows up to 20 additional minutes, still subject
  to the generation timeout.
- Recovery: programmatically set `resume_job_id` to `generation_id` to poll without resubmission.
  Reuse `idempotency_key_used` as `idempotency_key` after an uncertain submission.
- GET requests retry transient failures; billable POST submissions are not automatically repeated.

Model capabilities, API concurrency limits, quotas, and retention are determined by DreamAX.
No fixed model-comparison or quota values are hard-coded in this README.

## Parallel generation and recovery

Generation Count submits independent jobs concurrently. References are prepared once;
each supported model count field is set to 1. Actual server concurrency depends on the
DreamAX queue and account limits. Selecting more jobs increases billable usage.

Results retain request order, not completion order. Preview shows the first successful
result, and `images`/`videos` collect all successful results. Multi-job files receive
unique suffixes, including when FileOutputSettings specifies a fixed filename.
Partial success or timeout keeps downloaded results and known job IDs. A batch with
any successful result follows Succeeded with `generation_status=partial`; one with no
successful result follows Failed. Cancelling local waiting does not cancel server jobs.

For recovery, programmatically set `resume_job_ids` to unfinished IDs; no new jobs or
reference uploads are submitted and generation inputs are not required. A submission
with a lost response is recorded as `submission_unknown` with its key, never automatically
resubmitted. Reusing a batch key requires the same count and settings. Completed jobs
included in recovery will be downloaded again. Diagnostics are hidden by default.

## Documentation and licensing

- [Official node development guide](https://github.com/griptape-ai/griptape-nodes-node-development-guide)

The development guide is a technical reference. The DreamAX-authored integration code and
included examples are provided under the [MIT License](LICENSE). You may use, customize,
and redistribute them, including commercially, while retaining the required copyright
and license notices.

### API terms and support scope

- This license does not grant access to the DreamAX API or free generation Credits. API use requires a DreamAX account, an API Key, and the appropriate permissions, and remains subject to the applicable DreamAX agreement, service terms, and Credit billing policies.
- This package is a starting integration reference, not a complete SDK or a guarantee of compatibility with every model or Griptape version. Available functionality follows the DreamAX API and the environment in which the package runs.
- Support covers the supplied reference implementation. Customer-specific modifications, additional features, and compatibility work require separate agreement; they are not automatically included in support.
- Griptape and third-party dependencies retain their own licenses. This package's MIT License does not relicense those components. The software is provided without warranty as stated in the license.
