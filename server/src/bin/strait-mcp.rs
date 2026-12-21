use std::{io, process::ExitCode, time::Duration};

use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{Map, Value, json, value::RawValue};
use strait_contract::{ErrorCode, Response, WorkScope};
use strait_policy::Entry;
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    time::{Instant, sleep_until},
};

const PROTOCOL_VERSION: &str = "2025-11-25";
const TOOL_NAME: &str = "read_work";
const MAX_FRAME_BYTES: u64 = 16 * 1024;
const MIN_TOOL_INTERVAL: Duration = Duration::from_millis(50);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Message<'a> {
    jsonrpc: String,
    method: String,
    #[serde(borrow, default, deserialize_with = "present_raw")]
    id: Option<&'a RawValue>,
    #[serde(borrow, default, deserialize_with = "present_raw")]
    params: Option<&'a RawValue>,
}

fn present_raw<'de, D>(deserializer: D) -> Result<Option<&'de RawValue>, D::Error>
where
    D: Deserializer<'de>,
{
    // 省略と明示した null を区別する。
    <&RawValue>::deserialize(deserializer).map(Some)
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Initialize<'a> {
    protocol_version: String,
    #[serde(rename = "capabilities")]
    _capabilities: Map<String, Value>,
    #[serde(borrow)]
    client_info: &'a RawValue,
}

#[derive(Deserialize)]
struct ClientInfo {
    name: String,
    version: String,
}

#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct Metadata {
    #[serde(rename = "_meta")]
    _meta: Option<Map<String, Value>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ToolCall<'a> {
    name: String,
    #[serde(borrow, default, deserialize_with = "present_raw")]
    arguments: Option<&'a RawValue>,
    #[serde(rename = "_meta")]
    _meta: Option<Map<String, Value>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReadWorkArgs<'a> {
    #[serde(borrow)]
    scope: &'a RawValue,
}

#[derive(PartialEq)]
enum Phase {
    Start,
    AwaitInitialized,
    Ready,
}

struct Session {
    phase: Phase,
    next_tool_call: Instant,
}

#[derive(Serialize)]
#[serde(untagged)]
enum Answer<'a> {
    Success {
        jsonrpc: &'static str,
        id: &'a RawValue,
        result: Value,
    },
    Error {
        jsonrpc: &'static str,
        #[serde(skip_serializing_if = "Option::is_none")]
        id: Option<&'a RawValue>,
        error: Value,
    },
}

impl Session {
    async fn handle<'a>(&mut self, frame: &'a [u8]) -> Option<Answer<'a>> {
        let Ok(raw) = serde_json::from_slice::<&RawValue>(frame) else {
            return Some(rpc_error(None, -32700, "Parse error"));
        };
        let Some(message) = decode_object::<Message<'_>>(raw) else {
            return Some(rpc_error(None, -32600, "Invalid request"));
        };
        if message.jsonrpc != "2.0" {
            return Some(rpc_error(None, -32600, "Invalid request"));
        }
        let Some(raw_id) = message.id else {
            if self.phase == Phase::AwaitInitialized
                && message.method == "notifications/initialized"
                && metadata_only(message.params)
            {
                self.phase = Phase::Ready;
            }
            return None;
        };
        // JSON として検証済みの整数表記を固定幅整数や浮動小数点へ変換しない。
        let raw = raw_id.get();
        let digits = raw.strip_prefix('-').unwrap_or(raw);
        let integer = !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit());
        if !integer && serde_json::from_str::<String>(raw).is_err() {
            return Some(rpc_error(None, -32600, "Invalid request ID"));
        };
        Some(self.request(raw_id, &message).await)
    }

    async fn request<'a>(&mut self, id: &'a RawValue, message: &Message<'_>) -> Answer<'a> {
        let invalid_params = || rpc_error(Some(id), -32602, "Invalid params");
        let result = match message.method.as_str() {
            "ping" if metadata_only(message.params) => json!({}),
            "ping" => return invalid_params(),
            "initialize" if self.phase == Phase::Start => {
                let Some(params) = message.params.and_then(decode_object::<Initialize>) else {
                    return invalid_params();
                };
                let Some(client) = decode_object::<ClientInfo>(params.client_info) else {
                    return invalid_params();
                };
                if params.protocol_version.trim().is_empty()
                    || client.name.trim().is_empty()
                    || client.version.trim().is_empty()
                {
                    return invalid_params();
                }
                self.phase = Phase::AwaitInitialized;
                json!({
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": false}},
                    "serverInfo": {"name": "strait-mcp", "version": env!("CARGO_PKG_VERSION")}
                })
            }
            "initialize" => return rpc_error(Some(id), -32600, "Already initialized"),
            "notifications/initialized" => {
                return rpc_error(Some(id), -32600, "Expected notification");
            }
            "tools/list" | "tools/call" if self.phase != Phase::Ready => {
                return rpc_error(Some(id), -32002, "Server not initialized");
            }
            "tools/list" if metadata_only(message.params) => tool_list(),
            "tools/list" => return invalid_params(),
            "tools/call" => {
                sleep_until(self.next_tool_call).await;
                self.next_tool_call = Instant::now() + MIN_TOOL_INTERVAL;
                let Some(call) = message.params.and_then(decode_object::<ToolCall<'_>>) else {
                    return invalid_params();
                };
                if call.name != TOOL_NAME {
                    return rpc_error(Some(id), -32602, "Unknown tool");
                }
                if call
                    .arguments
                    .is_some_and(|raw| !raw.get().starts_with('{'))
                {
                    return invalid_params();
                }
                read_work(call.arguments).await
            }
            _ => return rpc_error(Some(id), -32601, "Method not found"),
        };
        Answer::Success {
            jsonrpc: "2.0",
            id,
            result,
        }
    }
}

fn decode_object<'a, T: Deserialize<'a>>(raw: &'a RawValue) -> Option<T> {
    // Serde の構造体は配列による位置指定も受け付けるため、先にオブジェクトを確認する。
    let json = raw.get();
    if !json.starts_with('{') {
        return None;
    }
    serde_json::from_str(json).ok()
}

fn metadata_only(params: Option<&RawValue>) -> bool {
    params.is_none_or(|raw| decode_object::<Metadata>(raw).is_some())
}

fn rpc_error<'a>(id: Option<&'a RawValue>, code: i32, message: &str) -> Answer<'a> {
    Answer::Error {
        jsonrpc: "2.0",
        id,
        error: json!({"code":code,"message":message}),
    }
}

fn tool_list() -> Value {
    let id = json!({
        "type": "string",
        "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        "not": {"const": "00000000-0000-0000-0000-000000000000"}
    });
    json!({
        "tools": [{
            "name": TOOL_NAME,
            "description": "ローカルで選択し、閲覧を許可された営業・自社集客・顧客運用の仕事の根拠と下書きを読む。",
            "annotations": {"readOnlyHint": true, "openWorldHint": false},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "object",
                        "properties": {
                            "business_id": id,
                            "purpose": {"type":"string", "enum": ["sales", "acquisition", "client_operations"]},
                            "work_id": id
                        },
                        "required": ["business_id", "purpose", "work_id"],
                        "additionalProperties": false
                    }
                },
                "required": ["scope"],
                "additionalProperties": false
            }
        }]
    })
}

async fn read_work(arguments: Option<&RawValue>) -> Value {
    // 起動設定が欠けていても、ツール引数の形式エラーを先に返す。
    let args = arguments
        .and_then(decode_object::<ReadWorkArgs<'_>>)
        .filter(|args| decode_object::<WorkScope>(args.scope).is_some());
    let response = match args {
        Some(args) => {
            // 生の scope を渡し、重複キーを失わず共通契約で検査する。
            let input = format!(
                r#"{{"operation":"read_work","scope":{}}}"#,
                args.scope.get()
            );
            strait_server::execute_work(Entry::Mcp, input.as_bytes()).await
        }
        None => json!(Response::Error {
            code: ErrorCode::InvalidInput,
        }),
    };
    json!({
        "isError": response["status"] == "error",
        "content": [{"type": "text", "text": response.to_string()}]
    })
}

async fn run() -> io::Result<()> {
    let mut input = BufReader::new(tokio::io::stdin());
    let mut output = tokio::io::stdout();
    let mut session = Session {
        phase: Phase::Start,
        next_tool_call: Instant::now(),
    };
    let mut frame = Vec::new();
    loop {
        frame.clear();
        let size = (&mut input)
            .take(MAX_FRAME_BYTES + 1)
            .read_until(b'\n', &mut frame)
            .await?;
        if size == 0 {
            return Ok(());
        }
        if size as u64 > MAX_FRAME_BYTES || frame.last() != Some(&b'\n') {
            return Err(io::ErrorKind::InvalidData.into());
        }
        if let Some(reply) = session.handle(&frame).await {
            let mut bytes = serde_json::to_vec(&reply)?;
            bytes.push(b'\n');
            output.write_all(&bytes).await?;
            output.flush().await?;
        }
    }
}

#[tokio::main]
async fn main() -> ExitCode {
    match run().await {
        Ok(()) => ExitCode::SUCCESS,
        Err(_) => ExitCode::FAILURE,
    }
}
