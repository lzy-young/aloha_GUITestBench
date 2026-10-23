# 第三方 API 中转接入

文档同步日期：2026-10-10。`relay_chat`、`relay_responses`、`relay_anthropic` 已内置在 `config.py`，日常接入只需选择角色预设并填写本地认证文件，无需复制完整 `profiles`。配置优先级见 [配置说明](CONFIGURATION.md)。

参照原 Aloha 的 `OPENAI_BASE_URL / OPENAI_API_KEY`、`CLAUDE_BASE_URL / CLAUDE_API_KEY` 配置习惯。中转接入只影响模型客户端，安卓环境、探索循环、两个 Agent 的职责和经验库保持原有调用链。

DS／Qwen 官方 OpenAI 兼容接口与中转统一读取 `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`，地址字段保留且允许覆盖。官方模型预设仍控制各自的推理参数；`relay_chat` 提供通用 Chat 请求，不自动根据模型名称猜测供应商扩展。不同服务共存用独立自定义 profile，避免共享地址／模型覆盖。

## 1. 最常见：OpenAI Chat 兼容中转

在本地 `config/api_keys.json` 中填写三个字段，保留其他已有字段：

```json
{
  "OPENAI_API_KEY": "中转站给你的Key",
  "OPENAI_BASE_URL": "https://你的中转地址/v1",
  "OPENAI_MODEL": "中转站提供的视觉模型名称"
}
```

修改 `config/config.yaml` 顶层角色选择：

```yaml
explorer_model: relay_chat
detector_model: relay_chat
```

`OPENAI_MODEL` 可以填写中转站给出的 DS／Qwen 模型别名，不要求与官方 API 名称相同。选择哪个协议取决于中转站提供的接口，不能根据模型名字推断。某个模型在中转站可列出，并不保证它能接收图片。

在项目根目录运行：

```powershell
$pythonExe = 'D:/anaconda3/envs/android/python.exe'
& $pythonExe -X utf8 -m dual_agent_explore --check_config
& $pythonExe -X utf8 -m dual_agent_explore --check_models
& $pythonExe -X utf8 -m dual_agent_explore
```

第一条检查生效的模型、`request_endpoints` 和凭据是否存在；不进行 API／设备调用。第二条真实请求中转站，检查图片输入与完整 JSON。第三条才准备应用并探索，启动前仍执行图片烟测。空白模板中的地址和模型是占位值，必须换成你的中转服务信息。

## 2. 其他中转协议

| 中转站提供的接口 | YAML 中的 profile | 认证／地址／模型字段 |
| --- | --- | --- |
| OpenAI Chat `/chat/completions` | `relay_chat` | `OPENAI_API_KEY`／`OPENAI_BASE_URL`／`OPENAI_MODEL` |
| OpenAI Responses `/responses` | `relay_responses` | 同上 |
| Anthropic `/messages` | `relay_anthropic` | `CLAUDE_API_KEY`／`CLAUDE_BASE_URL`／`CLAUDE_MODEL` |

例如 Claude 原生协议的中转，填入三个 `CLAUDE_*` 字段并把角色改为 `relay_anthropic`。若站点将 Claude 映射为 OpenAI Chat 格式，则选择 `relay_chat`，用对应的 `OPENAI_*` 字段。

Gemini 原生协议也可在 `profiles` 添加 `adapter: gemini` 配置，沿用已有图片和 SSE 适配器。未知私有协议仍需注册新适配器；不会自动转换未知响应格式。

若要复用原 Aloha 的认证文件，可在 YAML 中显式设置：

```yaml
api_keys_file: ../../GUIAgent/Aloha_Act/config/api_keys.json
```

相对路径以当前 YAML 所在目录为基准。程序不会自动修改或扫描旧文件；旧文件没有模型字段时，直接修改 relay profile 的 `model` 即可。默认仍使用新版本独立的认证文件。

## 3. 服务地址如何填写

内置三个 `relay_*` profile 开启 `normalize_base_url: true`，参照 Aloha 自动补全版本路径，并兼容中转站给出的完整接口 URL：

| `OPENAI_BASE_URL` 示例 | `relay_chat` 实际请求 |
| --- | --- |
| `https://relay.example` | `https://relay.example/v1/chat/completions` |
| `https://relay.example/v1/` | 同上 |
| `https://relay.example/v1/chat/completions` | 同上，不重复拼接 |
| `https://relay.example/gateway/v1` | `https://relay.example/gateway/v1/chat/completions` |

Responses 和 Anthropic 分别追加 `/responses` 和 `/messages`；已有版本路径保留。原官方 profile 默认不启用补全，继续按原有根路径约定运行。

特殊中转路由可在 YAML 追加可选 `profiles` 覆盖项；完整 `endpoint_url` 会被直接使用，不再追加任何路径：

```yaml
profiles:
  relay_chat:
    endpoint_url: https://relay.example/custom/inference
    # 或从本地文件读取完整地址：
    # endpoint_url_env: MY_RELAY_ENDPOINT
```

`endpoint_url` 优先于 `base_url`，所以修改根地址前应检查是否仍配置了完整接口。完整 URL 必须与所选协议和流式方式匹配；它只覆盖路径，不改变请求体或响应解析。

## 4. 认证及模型参数

默认认证由协议决定：Chat／Responses 使用 Bearer，Anthropic 使用 `x-api-key`，Gemini 使用 `x-goog-api-key`。站点要求不同方式时，在 profile 中设置：

```yaml
profiles:
  relay_anthropic:
    auth_type: bearer
```

可选 `auto`、`bearer`、`x-api-key`、`x-goog-api-key`。覆盖认证时只发送选中的凭据头，保留 Anthropic 版本等非认证头。需要租户、分组等固定非认证头，可以用 `headers`；密钥继续放在独立文件或环境变量。

内置 relay profile 默认不发送供应商专属的 thinking／reasoning／JSON 格式参数，先用提示词要求 JSON，以适配基础中转接口。供应商参数可按站点文档添加到 `options` 或已有字段；不支持的参数不会被失败重试自动删除。`options.stream: true` 可以开启支持的 SSE 协议。

两个角色默认共用 `OPENAI_MODEL`。要用同一中转站的两个不同模型，在可选 `profiles` 添加两个自定义配置，明确写出 `adapter`、`model`、`base_url`、`base_url_env`、`api_key_env` 和 `normalize_base_url`，然后独立选择两个角色。不同配置可以共用 `OPENAI_API_KEY`／`OPENAI_BASE_URL`，实际模型各写在 `model`，不要添加共享 `model_env` 来覆盖它们。多个中转站则使用不同查找名称。

环境变量优先于本地认证文件，再回落到 profile 的模型／地址值。密钥不进入配置快照或请求记录；实际请求模型、服务返回模型及失败状态仍保存为验收证据。

## 5. 验证范围

已通过本地 HTTP 中转契约测试：路径补全、完整接口、网关前缀、认证、模型别名、截图字节传输、响应模型记录、401 不重试及凭据隔离。测试网关使用模拟响应，不代表任何真实中转站或视觉模型已验收。

具体站点需提供其 URL、Key 和模型名称，再运行 `--check_models`；通过后按 [人工验收指南](FILES_AND_ACCEPTANCE_GUIDE.md) 在原安卓环境验证两个 Agent。第三方服务的限流、延迟、图片能力和额外参数以实际结果为准。
