# MinerU-Local-MCP-Kit

将本地 PDF 目录接到 Agent。用文件指纹续跑，显存不足时记录一次 CPU 降级。Python 3.11+，MCP 服务和模拟引擎仅依赖标准库。本目录可单独复制、安装和开源。

Connect an Agent to a local PDF inbox. The server exposes hardware inspection, resumable Markdown extraction and checkpoint inspection. Both transports share the same parser and workspace boundary. This directory is self-contained. Bring a separate MinerU 4.3 runtime and verified models for real extraction.

## Quick start / 快速开始

Create an input directory and put one PDF in it. From this directory, start a local demonstration with:

```powershell
python server.py --root D:/PDF-Inbox --engine mock --transport http --port 8794
```

Endpoint: `http://127.0.0.1:8794/mcp`. For stdio omit `--transport http --port 8794`. Mock returns a labelled fixture. For real inference select `--engine mineru` (default), install `mineru==4.3.0` in a separate environment and invoke that environment’s Python. Prepare ONNX models for Basic and a llama.cpp VLM for Standard. Set `MINERU_MODEL_BASE_DIR` if the models are outside the default MinerU home. The adapter verifies local models before each attempt and invokes the official stateless full-document command `mineru-kit parse`. [Upstream 4.3 CLI](https://github.com/opendatalab/MinerU/blob/mineru-4.3.0-released/docs/en/usage/cli_tools.md)

```powershell
mineru-kit models download --tier standard --small-backend onnx --vlm-engine llama-cpp --source modelscope
mineru-kit models verify --tier standard --small-backend onnx --vlm-engine llama-cpp
```

源码入口可以直接使用。安装为命令行工具时，从本目录运行 `python -m pip install .`，然后执行 `mineru-local-mcp --root D:/PDF-Inbox`。运行依赖为空，构建时需要 setuptools。只向可信的本机客户端开放专用目录。若连接云端模型，客户端可能将返回的 Markdown 发送给所选模型。

| Tool | Input | Returned data |
|---|---|---|
| `probe_local_hardware` | `{}` | CPU, RAM, GPU, disk, Python, symlink and vLLM diagnostics, route and advisory VRAM budget |
| `parse_document_to_markdown` | `{"path":"sample.pdf"}` | Markdown and metadata including SHA-256, requested/actual route, OOM events and relative artifact path |
| `inspect_parse_checkpoint` | `{}` | Persisted completed/failed records and per-document downgrade history for this workspace |

默认状态目录为输入目录下的 `.mineru-state`，可用 `--state` 改到独立目录。客户端只能提交白名单内的相对 PDF 路径。两个无参数工具都拒绝多余字段。显存预算是按总显存 80% 给出的规划值，实际可用显存随负载变化。

## Client setup / 客户端配置

以下示例假定服务入口在 `D:/MinerU-Local-MCP-Kit/server.py`。请将解释器、入口和收件目录改成自己的绝对路径。示例先用 mock 验证连接，真实环境就绪后将 mock 改为 mineru。

**Claude Code** · 在项目终端添加 stdio 服务，用 `claude mcp list` 查看连接。 [Claude Code MCP](https://code.claude.com/docs/en/mcp)

```powershell
claude mcp add --transport stdio mineru-local -- python D:/MinerU-Local-MCP-Kit/server.py --root D:/PDF-Inbox --engine mock
```

**Cursor** · 将以下服务条目合并到项目 `.cursor/mcp.json` 的 `mcpServers`。 [Cursor MCP 配置](https://cursor.com/guides/coding-agent-mcp)

```json
{
  "mcpServers": {
    "mineru-local": {
      "command": "python",
      "args": ["D:/MinerU-Local-MCP-Kit/server.py", "--root", "D:/PDF-Inbox", "--engine", "mock"]
    }
  }
}
```

**Cherry Studio** · 在设置的 MCP 服务器页手动添加。名称填 `mineru-local`，类型选 `stdio`，命令填 Python 可执行文件，参数按上方数组顺序逐项填写。保存并开启后查看工具列表。如果已启动 HTTP 示例，可选 Streamable HTTP，填写同一台电脑上的完整 `/mcp` 地址。

**DeepSeek Harness** · 在使用 `@deepseek-ai/dsh-mcp-client` 的配置中加入下列条目，先启动上方 HTTP 示例。本地 MCP 服务自身无需账号或密钥。 [DeepSeek Harness MCP client](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)

```yaml
- id: mineru-local-client
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: mineru-local
    transport: streamable-http
    url: http://127.0.0.1:8794/mcp
```

**验收 / Smoke check.** List tools, probe hardware, parse `sample.pdf` twice, then inspect the checkpoint. The second result has `metadata.status=skipped`. A request for `../sample.pdf` returns a tool error. These are protocol-level checks; the four named client UIs are integration recipes.

## Protocol and license

Supports initialization and tool sessions for MCP 2025-03-26, 2025-06-18 and 2025-11-25. Stdio uses one UTF-8 JSON-RPC message per line. Streamable HTTP uses POST with JSON responses, 202 for notifications, session IDs and DELETE for teardown. GET returns 405; the service does not need a server-initiated SSE stream. Only local origins are accepted. [MCP transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

Original adapter code is licensed under Apache-2.0. Upstream MinerU uses its own license based on Apache-2.0 with additional terms. Model weights and upstream binaries are acquired separately. [Adapter license](LICENSE) · [MinerU 4.3 license](https://github.com/opendatalab/MinerU/blob/mineru-4.3.0-released/LICENSE.md) · [Architecture decision](docs/ADR-001-oom-fallback-and-checkpoint.md)

<!-- mcp-name: io.github.eye-of-rebirth/mineru-local-mcp-kit -->
