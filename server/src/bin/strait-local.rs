//! 架空データ専用の一時サーバー。通常の API 起動には接続しない。
use laravel::{
    Application,
    axum::{
        self, Json, RequestExt,
        body::Bytes,
        extract::{DefaultBodyLimit, Request, State},
        http::{HeaderMap, Method, StatusCode},
        middleware::{self, Next},
        response::{IntoResponse, Response},
        routing::get,
    },
    config::Env,
};
use std::{
    env,
    io::{self, Write},
    net::Ipv4Addr,
    sync::Arc,
};
use strait_policy::Entry;
use strait_server::{
    execute_work, web_action, web_api_allowed, web_contacts, web_context, web_file_report,
    web_intake, web_outcome, web_receipt, web_selection,
};
use tokio::net::TcpListener;

struct Access {
    host: String,
    origin: String,
    authorization: String,
}

fn exact(headers: &HeaderMap, name: &str, value: &str) -> bool {
    let mut values = headers.get_all(name).iter();
    values
        .next()
        .is_some_and(|v| v.as_bytes() == value.as_bytes())
        && values.next().is_none()
}

async fn local_only(State(access): State<Arc<Access>>, req: Request, next: Next) -> Response {
    let headers = req.headers();
    let static_file = matches!(req.uri().path(), "/" | "/assets/app.css" | "/assets/app.js")
        && matches!(*req.method(), Method::GET | Method::HEAD);
    let trusted = exact(headers, "host", &access.host)
        && (!headers.contains_key("origin") || exact(headers, "origin", &access.origin))
        && req.uri().query().is_none()
        && (static_file
            || (req.method() == Method::POST
                && web_api_allowed(req.uri().path())
                && exact(headers, "authorization", &access.authorization)
                && exact(headers, "content-type", "application/json")));
    let mut reply = if trusted {
        // 内側のルーターが既定上限を変更する前に、本文ストリームへ上限を適用する。
        let result = next.run(req.with_limited_body()).await;
        if result.status() == StatusCode::PAYLOAD_TOO_LARGE {
            (
                result.status(),
                Json(serde_json::json!({"status":"error","code":"invalid_input"})),
            )
                .into_response()
        } else {
            result
        }
    } else {
        (
            StatusCode::FORBIDDEN,
            Json(serde_json::json!({"status":"error","code":"denied"})),
        )
            .into_response()
    };
    let headers = reply.headers_mut();
    headers.insert("cache-control", "no-store".parse().unwrap());
    headers.insert("x-content-type-options", "nosniff".parse().unwrap());
    headers.insert("referrer-policy", "no-referrer".parse().unwrap());
    headers.insert("content-security-policy","default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'".parse().unwrap());
    reply
}

fn asset(file: &str, mime: &'static str) -> Response {
    match std::fs::read(file) {
        Ok(content) => ([("content-type", mime)], content).into_response(),
        Err(_) => StatusCode::NOT_FOUND.into_response(),
    }
}

// 管理接続を持たない検証器。共通要求と読取結果の両方に戻せる架空例だけを通す。
fn checked_fixture() -> Option<String> {
    use strait_contract::{Id, Purpose, Request, Timestamp};
    #[derive(serde::Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Packet {
        run_id: Id,
        recorded_at: Timestamp,
        input: Request,
        candidates: serde_json::Value,
    }
    let packet: Packet = serde_json::from_reader(io::stdin().lock()).ok()?;
    let Request::RequestResearch {
        scope,
        ref target,
        ref period,
        ..
    } = packet.input
    else {
        return None;
    };
    if scope.purpose != Purpose::Sales || packet.candidates.as_array()?.len() != 2 {
        return None;
    }
    let check = serde_json::json!({"status":"ok","result":{
        "operation":"read_work","scope":scope,"target":target,"period":period,
        "candidates":packet.candidates,"metrics":[],"drafts":[]
    }});
    let strait_contract::Response::Ok {
        result: strait_contract::Reply::ReadWork { candidates, .. },
    } = serde_json::from_value(check).ok()?
    else {
        return None;
    };
    for candidate in &candidates {
        let [source] = candidate.evidence.as_slice() else {
            return None;
        };
        if !candidate.in_comparison {
            return None;
        }
        candidate.checked_at.checked_utc()?;
        source.acquired_at.checked_utc()?;
    }
    Some(
        serde_json::json!({"run_id":packet.run_id,"recorded_at":packet.recorded_at,
        "input":packet.input,"candidates":candidates})
        .to_string(),
    )
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    if env::args().nth(1).as_deref() == Some("--check-fixture") {
        println!("{}", checked_fixture().ok_or("invalid fixture")?);
        return Ok(());
    }
    if let Some(mode @ ("--find-sales" | "--inspect-sales")) = env::args().nth(1).as_deref() {
        use std::io::Read;
        let mut input = String::new();
        io::stdin().take(65_537).read_to_string(&mut input)?;
        if input.len() > 65_536 {
            return Err("input too large".into());
        }
        let output = if mode == "--inspect-sales" {
            strait_server::inspect_sales(&input)
                .await
                .map(|rows| serde_json::to_string(&rows))
        } else {
            strait_server::find_sales(&input)
                .await
                .map(|rows| serde_json::to_string(&rows))
        };
        println!("{}", output.map_err(|_| "discovery unavailable")??);
        return Ok(());
    }
    let token = env::var("STRAIT_WEB_TOKEN")?;
    if token.len() != 64
        || !token
            .bytes()
            .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
    {
        return Err("invalid local session".into());
    }
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await?;
    let host = listener.local_addr()?.to_string();
    let origin = format!("http://{host}");
    let access = Arc::new(Access {
        host,
        origin: origin.clone(),
        authorization: format!("Bearer {token}"),
    });
    let app = Application::configure()
        .replace_env(Env::from_iter([("APP_URL", origin.as_str())]))
        .with_routing(|routing, _| {
            routing.api(|route| {
                route.post("/context", async |body: Bytes| {
                    if !matches!(serde_json::from_slice(&body), Ok(serde_json::Value::Object(map)) if map.is_empty()) {
                        return Json(serde_json::json!({"status":"error","code":"invalid_input"}));
                    }
                    Json(web_context().await)
                });
                route.post("/selection", async |body: Bytes| {
                    Json(web_selection(&body).await)
                });
                route.post("/work", async |body: Bytes| {
                    Json(execute_work(Entry::Web, &body).await)
                });
                route.post("/file-report", async |body: Bytes| {
                    Json(web_file_report(&body).await)
                });
                route.post("/research", async |body: Bytes| {
                    Json(web_receipt(&body).await)
                });
                route.post("/contact", async |body: Bytes| {
                    Json(web_contacts(&body).await)
                });
                route.post("/outcome", async |body: Bytes| {
                    Json(web_outcome(&body).await)
                });
                route.post("/intake", async |body: Bytes| {
                    Json(web_intake(&body).await)
                });
                route.post("/action", async |body: Bytes| {
                    Json(web_action(&body).await)
                });
            });
        })
        .create();
    app.boot().await.map_err(|_| "local startup failed")?;
    let router = app
        .into_router()
        .route(
            "/",
            get(async || asset("web/dist/index.html", "text/html; charset=utf-8")),
        )
        .route(
            "/assets/app.js",
            get(async || asset("web/dist/assets/app.js", "text/javascript")),
        )
        .route(
            "/assets/app.css",
            get(async || asset("web/dist/assets/app.css", "text/css")),
        )
        .layer(middleware::from_fn_with_state(access, local_only))
        .layer(DefaultBodyLimit::max(65536));
    println!("{origin}");
    io::stdout().flush()?;
    axum::serve(listener, router).await?;
    Ok(())
}
