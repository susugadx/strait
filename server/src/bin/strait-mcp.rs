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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SaveDraftArgs<'a> {
    #[serde(borrow)]
    scope: &'a RawValue,
    #[serde(borrow)]
    request_id: &'a RawValue,
    #[serde(borrow)]
    target: &'a RawValue,
    #[serde(borrow)]
    draft: &'a RawValue,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RecordContactArgs<'a> {
    #[serde(borrow)]
    scope: &'a RawValue,
    #[serde(borrow)]
    request_id: &'a RawValue,
    #[serde(borrow)]
    artifact_id: &'a RawValue,
    #[serde(borrow)]
    revision: &'a RawValue,
    #[serde(borrow)]
    kind: &'a RawValue,
    #[serde(borrow)]
    note: &'a RawValue,
}

#[derive(Clone, Copy)]
enum Tool {
    ReadWork,
    SaveDraft,
    RecordContact,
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
    tools: &'static [Tool],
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
            "tools/list" if metadata_only(message.params) => tool_list(self.tools),
            "tools/list" => return invalid_params(),
            "tools/call" => {
                sleep_until(self.next_tool_call).await;
                self.next_tool_call = Instant::now() + MIN_TOOL_INTERVAL;
                let Some(call) = message.params.and_then(decode_object::<ToolCall<'_>>) else {
                    return invalid_params();
                };
                let Some(tool) = self.tools.iter().find(|tool| tool.name() == call.name) else {
                    return rpc_error(Some(id), -32602, "Unknown tool");
                };
                if call
                    .arguments
                    .is_some_and(|raw| !raw.get().starts_with('{'))
                {
                    return invalid_params();
                }
                tool.call(call.arguments).await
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

fn tool_list(tools: &[Tool]) -> Value {
    let id = json!({
        "type": "string",
        "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        "not": {"const": "00000000-0000-0000-0000-000000000000"}
    });
    let scope = json!({
        "type": "object",
        "properties": {
            "business_id": id,
            "purpose": {"type":"string", "enum": ["sales", "acquisition", "client_operations"]},
            "work_id": id
        },
        "required": ["business_id", "purpose", "work_id"],
        "additionalProperties": false
    });
    let tools: Vec<Value> = tools.iter().map(|tool| tool.info(&scope, &id)).collect();
    json!({"tools": tools})
}

fn required_object<const N: usize>(fields: [(&str, Value); N]) -> Value {
    let required = fields.each_ref().map(|(name, _)| *name);
    let properties: Map<String, Value> = fields
        .into_iter()
        .map(|(name, schema)| (name.to_owned(), schema))
        .collect();
    json!({
        "type": "object",
        "properties": properties,
        "required": &required[..],
        "additionalProperties": false
    })
}

fn save_draft_schema(scope: &Value, id: &Value) -> Value {
    let revision = json!({"type": "integer", "minimum": 1, "maximum": i32::MAX});
    let version_ref = |name| required_object([(name, id.clone()), ("revision", revision.clone())]);
    let source_ref = version_ref("source_id");
    let sources = |minimum| {
        json!({
            "type": "array", "items": source_ref, "minItems": minimum, "uniqueItems": true
        })
    };
    // 共通契約の Text と同じ空白文字だけの本文と NUL を拒否する。
    let text = json!({
        "type": "string",
        "pattern": r"[^\u0009-\u000D\u0020\u0085\u00A0\u1680\u2000-\u200A\u2028\u2029\u202F\u205F\u3000]",
        "not": {"pattern": r"\u0000"}
    });
    let sale = required_object([
        ("candidate_id", id.clone()),
        ("proposal", text.clone()),
        ("outreach", text.clone()),
        ("source_versions", sources(0)),
        (
            "outcome_versions",
            json!({
                "type": "array", "maxItems": 0,
                "description": "このローカルの営業保存では観測版の引用が許可されていないため、空配列を指定する。"
            }),
        ),
    ]);
    let article = required_object([
        ("kind", json!({"const": "article"})),
        ("theme", text.clone()),
        ("rationale", text.clone()),
        ("demand_hypothesis", text.clone()),
        ("headline", text.clone()),
        ("body", text.clone()),
        ("metric", text.clone()),
        ("source_versions", sources(1)),
    ]);
    let derived_copy = required_object([
        ("kind", json!({"enum": ["social", "site"]})),
        ("body", text.clone()),
        ("metric", text.clone()),
        ("article", version_ref("artifact_id")),
        ("source_versions", sources(1)),
    ]);
    let report = required_object([
        ("body", text.clone()),
        ("uncertainties", text.clone()),
        ("next_steps", text),
        ("before", source_ref.clone()),
        ("after", source_ref),
    ]);
    let target = json!({
        "type": "object",
        "oneOf": [
            required_object([("mode", json!({"const": "create"}))]),
            required_object([
                ("mode", json!({"const": "revise"})),
                ("artifact_id", id.clone()),
                ("revision", revision),
            ])
        ]
    });
    let for_purpose = |purpose, draft| {
        json!({
            "properties": {
                "scope": {"properties": {"purpose": {"const": purpose}}},
                "draft": draft
            }
        })
    };
    let mut schema = required_object([
        ("scope", scope.clone()),
        ("request_id", id.clone()),
        ("target", target),
        ("draft", json!({"type": "object"})),
    ]);
    schema["oneOf"] = json!([
        for_purpose("sales", sale),
        for_purpose("acquisition", json!({"oneOf": [article, derived_copy]})),
        for_purpose("client_operations", report),
    ]);
    schema
}

fn record_contact_schema(scope: &Value, id: &Value) -> Value {
    let mut scope = scope.clone();
    scope["properties"]["purpose"] = json!({"const": "sales"});
    required_object([
        ("scope", scope),
        ("request_id", id.clone()),
        ("artifact_id", id.clone()),
        (
            "revision",
            json!({"type": "integer", "minimum": 1, "maximum": i32::MAX}),
        ),
        (
            "kind",
            json!({"type": "string", "enum": ["contacted", "no_reply", "replied", "lost"]}),
        ),
        (
            "note",
            json!({"type": "string", "maxLength": 2000, "not": {"pattern": r"\u0000"}}),
        ),
    ])
}

impl Tool {
    fn name(self) -> &'static str {
        match self {
            Self::ReadWork => "read_work",
            Self::SaveDraft => "save_draft",
            Self::RecordContact => "record_contact",
        }
    }

    fn info(self, scope: &Value, id: &Value) -> Value {
        let (description, read_only, input_schema) = match self {
            Self::ReadWork => (
                "ローカルで選択し、閲覧を許可された営業・自社集客・顧客運用の仕事の根拠と下書きを読む。",
                true,
                required_object([("scope", scope.clone())]),
            ),
            Self::SaveDraft => (
                "明示的に許可された仕事の下書きを作成・改訂する。保存した成果物 ID と版を返す。",
                false,
                save_draft_schema(scope, id),
            ),
            Self::RecordContact => (
                "保存済みの営業提案の版に、手元で確認した接触結果を追記する。実際の送信は行わない。",
                false,
                record_contact_schema(scope, id),
            ),
        };
        json!({
            "name": self.name(),
            "description": description,
            "annotations": {"readOnlyHint": read_only, "openWorldHint": false},
            "inputSchema": input_schema
        })
    }

    fn input(self, arguments: &RawValue) -> Option<String> {
        // 生の引数を保持し、業務契約の検査で重複キーを検出できるようにする。
        match self {
            Self::ReadWork => {
                let args = decode_object::<ReadWorkArgs<'_>>(arguments)?;
                decode_object::<WorkScope>(args.scope)?;
                Some(format!(
                    r#"{{"operation":"{}","scope":{}}}"#,
                    self.name(),
                    args.scope.get()
                ))
            }
            Self::SaveDraft => {
                let args = decode_object::<SaveDraftArgs<'_>>(arguments)?;
                decode_object::<WorkScope>(args.scope)?;
                Some(format!(
                    r#"{{"operation":"{}","scope":{},"request_id":{},"target":{},"draft":{}}}"#,
                    self.name(),
                    args.scope.get(),
                    args.request_id.get(),
                    args.target.get(),
                    args.draft.get()
                ))
            }
            Self::RecordContact => {
                let args = decode_object::<RecordContactArgs<'_>>(arguments)?;
                decode_object::<WorkScope>(args.scope)?;
                Some(format!(
                    r#"{{"operation":"{}","scope":{},"request_id":{},"artifact_id":{},"revision":{},"kind":{},"note":{}}}"#,
                    self.name(),
                    args.scope.get(),
                    args.request_id.get(),
                    args.artifact_id.get(),
                    args.revision.get(),
                    args.kind.get(),
                    args.note.get()
                ))
            }
        }
    }

    async fn call(self, arguments: Option<&RawValue>) -> Value {
        let response = match arguments.and_then(|args| self.input(args)) {
            Some(input) => match self {
                Self::ReadWork | Self::SaveDraft => {
                    strait_server::execute_work(Entry::Mcp, input.as_bytes()).await
                }
                Self::RecordContact => strait_server::mcp_record_contact(input.as_bytes()).await,
            },
            None => json!(Response::Error {
                code: ErrorCode::InvalidInput,
            }),
        };
        json!({
            "isError": response["status"] == "error",
            "content": [{"type": "text", "text": response.to_string()}]
        })
    }
}

async fn run() -> io::Result<()> {
    let mut input = BufReader::new(tokio::io::stdin());
    let mut output = tokio::io::stdout();
    let mut session = Session {
        phase: Phase::Start,
        next_tool_call: Instant::now(),
        tools: match (
            strait_server::mcp_save_enabled(),
            strait_server::mcp_record_enabled(),
        ) {
            (false, false) => &[Tool::ReadWork],
            (true, false) => &[Tool::ReadWork, Tool::SaveDraft],
            (false, true) => &[Tool::ReadWork, Tool::RecordContact],
            (true, true) => &[Tool::ReadWork, Tool::SaveDraft, Tool::RecordContact],
        },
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
