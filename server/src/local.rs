//! 架空例を通すためのローカル接続。実利用者の認証や運用中の DB 接続には使わない。

use std::{env, num::NonZeroU128, time::Duration};

use strait_contract::{ErrorCode, Id, Purpose, Request, Response, WorkScope};
use strait_policy::{Entry, Session};
use tokio_postgres::Client;
use uuid::Uuid;

use crate::{contact, sales};

pub(crate) struct Context {
    pub scope: WorkScope,
    pub session: Session,
    pub issuance: Option<Uuid>,
    pub may_save: bool,
    pub may_record_contact: bool,
}

struct McpAccess {
    issuance: Uuid,
    save: bool,
    record_contact: bool,
}

// 資格を指定した起動では、誤設定があっても既定の閲覧経路へ戻さない。
fn mcp_access() -> Result<Option<McpAccess>, ErrorCode> {
    let save = env::var_os("STRAIT_MCP_SAVE_DRAFT");
    let record = env::var_os("STRAIT_MCP_RECORD_CONTACT");
    if save.is_none() && record.is_none() && env::var_os("STRAIT_MCP_ISSUANCE").is_none() {
        return Ok(None);
    }
    let key = id("STRAIT_MCP_ISSUANCE").map_err(|_| ErrorCode::Denied)?;
    Ok(Some(McpAccess {
        issuance: crate::access::uuid(key),
        save: save.as_deref() == Some("1".as_ref()),
        record_contact: record.as_deref() == Some("1".as_ref()),
    }))
}

/// 起動時に保存ツールを表示するかだけを決める。操作の許可は毎回 DB と照合する。
pub fn mcp_save_enabled() -> bool {
    matches!(mcp_access(), Ok(Some(access)) if access.save)
}

/// 資格と追記の指定がある営業の試験だけで表示する。許可は接続ごとに DB が照合する。
pub fn mcp_record_enabled() -> bool {
    matches!(Context::load(Entry::Mcp), Ok(ctx) if ctx.may_record_contact)
}

fn id(key: &str) -> Result<Id, ErrorCode> {
    Id::try_from(env::var(key).map_err(|_| ErrorCode::Unavailable)?)
        .map_err(|_| ErrorCode::Unavailable)
}

pub(crate) fn number(id: Id) -> NonZeroU128 {
    // Id が検証した非ゼロの標準表記。
    NonZeroU128::new(Uuid::parse_str(&String::from(id)).unwrap().as_u128()).unwrap()
}

impl Context {
    pub fn load_worker() -> Result<Self, ErrorCode> {
        Self::load_for(Entry::Worker, id("STRAIT_WORKER_ACTOR")?)
    }

    pub fn load(entry: Entry) -> Result<Self, ErrorCode> {
        let actor = match entry {
            Entry::Web => id("STRAIT_WEB_ACTOR")?,
            Entry::Mcp => id("STRAIT_MCP_ACTOR")?,
            Entry::Worker => return Err(ErrorCode::Denied),
        };
        Self::load_for(entry, actor)
    }

    fn load_for(entry: Entry, actor: Id) -> Result<Self, ErrorCode> {
        let scope = WorkScope {
            business_id: id("STRAIT_BUSINESS_ID")?,
            purpose: match env::var("STRAIT_PURPOSE").as_deref() {
                Ok("sales") => Purpose::Sales,
                _ if entry == Entry::Worker => return Err(ErrorCode::Denied),
                Err(env::VarError::NotPresent) => Purpose::Sales,
                Ok("acquisition") => Purpose::Acquisition,
                Ok("client_operations") => Purpose::ClientOperations,
                Ok("exploration") if entry == Entry::Web => Purpose::Exploration,
                _ => return Err(ErrorCode::Denied),
            },
            work_id: id("STRAIT_WORK_ID")?,
        };
        let issued = if entry == Entry::Mcp {
            mcp_access()?
        } else {
            None
        };
        Ok(Self {
            scope,
            issuance: issued.as_ref().map(|access| access.issuance),
            may_save: entry == Entry::Web || issued.as_ref().is_some_and(|access| access.save),
            may_record_contact: scope.purpose == Purpose::Sales
                && issued.is_some_and(|access| access.record_contact),
            session: Session {
                actor_id: number(actor),
                selected_business_id: number(scope.business_id),
                entry,
            },
        })
    }

    async fn run(&self, request: Request) -> Result<Response, ErrorCode> {
        if request.scope() != self.scope
            || !match &request {
                Request::ReadWork { .. } => true,
                Request::SaveDraft { .. } => self.may_save,
                Request::RequestResearch { .. } => self.session.entry == Entry::Web,
            }
        {
            return Err(ErrorCode::Denied);
        }
        let mut client = connect().await?;
        sales::execute(&mut client, self, &request).await
    }
}

#[cfg(any(windows, test))]
mod windows;

const LAB_KEYS: [&str; 3] = [
    "STRAIT_LAB_PORT",
    "STRAIT_LAB_PASSWORD",
    "STRAIT_LAB_CLUSTER",
];
const LAB_DB: &str = "strait_lab";
const LAB_LOGIN: &str = "strait_local";
const CONNECT_TIMEOUT: Duration = Duration::from_secs(3);

fn lab_config() -> tokio_postgres::Config {
    let mut config = tokio_postgres::Config::new();
    config
        .dbname(LAB_DB)
        .user(LAB_LOGIN)
        .connect_timeout(CONNECT_TIMEOUT);
    config
}

#[cfg(unix)]
pub(crate) async fn connect() -> Result<Client, ErrorCode> {
    use std::{fs, os::unix::fs::PermissionsExt, path::PathBuf};
    if LAB_KEYS.iter().any(|key| env::var_os(key).is_some()) {
        return Err(ErrorCode::Unavailable);
    }
    let dir = PathBuf::from(env::var_os("STRAIT_SOCKET").ok_or(ErrorCode::Unavailable)?);
    let metadata = fs::symlink_metadata(&dir).map_err(|_| ErrorCode::Unavailable)?;
    if !metadata.is_dir()
        || metadata.permissions().mode() & 0o077 != 0
        || !dir.is_absolute()
        || !dir
            .file_name()
            .is_some_and(|n| n.to_string_lossy().starts_with("strait-local-"))
    {
        return Err(ErrorCode::Unavailable);
    }
    let (client, connection) = lab_config()
        .host_path(&dir)
        .port(5432)
        .connect(tokio_postgres::NoTls)
        .await
        .map_err(|_| ErrorCode::Unavailable)?;
    tokio::spawn(async move {
        let _ = connection.await;
    });
    setup_session(&client).await?;
    Ok(client)
}

#[cfg(windows)]
pub(crate) async fn connect() -> Result<Client, ErrorCode> {
    windows::connect(|key| env::var_os(key)).await
}

#[cfg(not(any(unix, windows)))]
pub(crate) async fn connect() -> Result<Client, ErrorCode> {
    Err(ErrorCode::Unavailable)
}

async fn setup_session(client: &Client) -> Result<(), ErrorCode> {
    // すべての入口で begin_access が要求する分離レベルを使う。
    client
        .batch_execute(
            "SET ROLE strait_app; SET default_transaction_isolation='read committed';
             SET statement_timeout='8s'; SET lock_timeout='5s'; SET timezone='UTC';
             SET search_path=pg_catalog, strait, pg_temp",
        )
        .await
        .map_err(|_| ErrorCode::Unavailable)
}

pub async fn execute_local(entry: Entry, input: &[u8]) -> Response {
    let call = async {
        let request = Request::from_json(input)?;
        Context::load(entry)?.run(request).await
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| Response::Error { code })
}

/// 仕事の種類は起動時の設定で限定する。入力から認証主体や利用目的を選ばせない。
pub async fn execute_work(entry: Entry, input: &[u8]) -> serde_json::Value {
    let call = async {
        let ctx = Context::load(entry)?;
        match ctx.scope.purpose {
            Purpose::Sales => {
                let response = ctx.run(Request::from_json(input)?).await?;
                serde_json::to_value(response).map_err(|_| ErrorCode::Unavailable)
            }
            Purpose::Exploration => crate::exploration::execute(&ctx, input).await,
            Purpose::Acquisition | Purpose::ClientOperations => {
                crate::folio::execute(&ctx, input).await
            }
        }
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| serde_json::json!(Response::Error { code }))
}

pub async fn web_outcome(input: &[u8]) -> serde_json::Value {
    let call = async {
        let ctx = Context::load(Entry::Web)?;
        crate::outcome::execute(&ctx, input).await
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| serde_json::json!(Response::Error { code }))
}

pub async fn web_intake(input: &[u8]) -> serde_json::Value {
    let call = async {
        let ctx = Context::load(Entry::Web)?;
        crate::intake::execute(&ctx, input).await
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| serde_json::json!(Response::Error { code }))
}

pub async fn web_action(input: &[u8]) -> serde_json::Value {
    let call = async {
        let ctx = Context::load(Entry::Web)?;
        crate::action::execute(&ctx, input).await
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| serde_json::json!(Response::Error { code }))
}

pub async fn web_contacts(input: &[u8]) -> serde_json::Value {
    contacts(Entry::Web, input).await
}

pub async fn mcp_record_contact(input: &[u8]) -> serde_json::Value {
    contacts(Entry::Mcp, input).await
}

async fn contacts(entry: Entry, input: &[u8]) -> serde_json::Value {
    let call = async {
        let ctx = Context::load(entry)?;
        contact::execute(&ctx, input).await
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| serde_json::json!(Response::Error { code }))
}

fn research_demo() -> bool {
    env::var_os("STRAIT_WEB_RESEARCH_DEMO").as_deref() == Some("1".as_ref())
}

pub(super) fn selection_demo() -> Result<bool, ErrorCode> {
    let enabled = env::var_os("STRAIT_WEB_SELECTION_DEMO").as_deref() == Some("1".as_ref());
    if enabled && research_demo() {
        return Err(ErrorCode::Denied);
    }
    Ok(enabled)
}

/// 手動確認の起動中は、通常の読取や追加調査を含む他の業務 API を閉じる。
pub fn web_api_allowed(path: &str) -> bool {
    match selection_demo() {
        Ok(true) => matches!(path, "/api/context" | "/api/selection"),
        Ok(false) => path != "/api/selection",
        Err(_) => false,
    }
}

pub async fn web_context() -> serde_json::Value {
    let call = async {
        let ctx = Context::load(Entry::Web)?;
        let selection = selection_demo()?;
        if selection && ctx.scope.purpose != Purpose::Sales {
            return Err(ErrorCode::Denied);
        }
        let mut client = connect().await?;
        if selection {
            let tx = crate::access::begin_research(&mut client, &ctx).await?;
            tx.commit().await.map_err(|_| ErrorCode::Unavailable)?;
            return Ok(serde_json::json!({"scope":ctx.scope,"selection_demo":true}));
        }
        let tx = client
            .transaction()
            .await
            .map_err(|_| ErrorCode::Unavailable)?;
        let allowed = contact::check_read(&tx, &ctx).await?;
        tx.commit().await.map_err(|_| ErrorCode::Unavailable)?;
        if !allowed {
            return Err(ErrorCode::Denied);
        }
        let mut context = serde_json::json!({"scope":ctx.scope});
        // 専用デモの表示指定。閲覧や調査の許可は各操作で改めて確認する。
        if ctx.scope.purpose == Purpose::Sales && research_demo() {
            context["research_demo"] = serde_json::Value::Bool(true);
        }
        Ok(context)
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| serde_json::json!(Response::Error { code }))
}
