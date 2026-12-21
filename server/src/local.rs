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
    pub fn load(entry: Entry) -> Result<Self, ErrorCode> {
        let scope = WorkScope {
            business_id: id("STRAIT_BUSINESS_ID")?,
            purpose: match env::var("STRAIT_PURPOSE").as_deref() {
                Err(env::VarError::NotPresent) | Ok("sales") => Purpose::Sales,
                Ok("acquisition") => Purpose::Acquisition,
                Ok("client_operations") => Purpose::ClientOperations,
                _ => return Err(ErrorCode::Denied),
            },
            work_id: id("STRAIT_WORK_ID")?,
        };
        let actor = match entry {
            Entry::Web => id("STRAIT_WEB_ACTOR")?,
            Entry::Mcp => id("STRAIT_MCP_ACTOR")?,
            _ => return Err(ErrorCode::Denied),
        };
        Ok(Self {
            scope,
            session: Session {
                actor_id: number(actor),
                selected_business_id: number(scope.business_id),
                entry,
            },
        })
    }

    async fn run(&self, request: Request) -> Result<Response, ErrorCode> {
        if request.scope() != self.scope
            || !matches!(
                (self.session.entry, &request),
                (Entry::Web | Entry::Mcp, Request::ReadWork { .. })
                    | (Entry::Web, Request::SaveDraft { .. })
                    | (Entry::Web, Request::RequestResearch { .. })
            )
        {
            return Err(ErrorCode::Denied);
        }
        let mut client = connect().await?;
        sales::execute(&mut client, self.session, &request).await
    }
}

#[cfg(unix)]
pub(crate) async fn connect() -> Result<Client, ErrorCode> {
    use std::{fs, os::unix::fs::PermissionsExt, path::PathBuf};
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
    let (client, connection) = tokio_postgres::Config::new()
        .host_path(&dir)
        .port(5432)
        .dbname("strait_lab")
        .user("strait_local")
        .connect_timeout(Duration::from_secs(3))
        .connect(tokio_postgres::NoTls)
        .await
        .map_err(|_| ErrorCode::Unavailable)?;
    tokio::spawn(async move {
        let _ = connection.await;
    });
    client.batch_execute("SET ROLE strait_app; SET statement_timeout='8s'; SET lock_timeout='5s'; SET timezone='UTC'; SET search_path=pg_catalog, strait, pg_temp")
        .await.map_err(|_| ErrorCode::Unavailable)?;
    Ok(client)
}

#[cfg(not(unix))]
pub(crate) async fn connect() -> Result<Client, ErrorCode> {
    Err(ErrorCode::Unavailable)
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
        if ctx.scope.purpose == Purpose::Sales {
            let response = ctx.run(Request::from_json(input)?).await?;
            serde_json::to_value(response).map_err(|_| ErrorCode::Unavailable)
        } else {
            crate::folio::execute(&ctx, input).await
        }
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
    let call = async {
        let ctx = Context::load(Entry::Web)?;
        contact::execute(&ctx, input).await
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| serde_json::json!(Response::Error { code }))
}

pub async fn web_context() -> serde_json::Value {
    let call = async {
        let ctx = Context::load(Entry::Web)?;
        let mut client = connect().await?;
        let tx = client
            .transaction()
            .await
            .map_err(|_| ErrorCode::Unavailable)?;
        let allowed = contact::check_read(&tx, &ctx).await?;
        tx.commit().await.map_err(|_| ErrorCode::Unavailable)?;
        if !allowed {
            return Err(ErrorCode::Denied);
        }
        Ok(serde_json::json!({"scope":ctx.scope}))
    };
    tokio::time::timeout(Duration::from_secs(12), call)
        .await
        .unwrap_or(Err(ErrorCode::Unavailable))
        .unwrap_or_else(|code| serde_json::json!(Response::Error { code }))
}
