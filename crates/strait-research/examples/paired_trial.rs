//! 架空の顧客運用1問を使う結合試験。採点キーはこのプロセスに渡さない。
use std::num::NonZeroU128;

use serde_json::{Value, json};
use strait_contract::{Id, Purpose, Request, SourceRef};
use strait_policy::{self as policy, Entry, Grant, Operation, Session};
use strait_research::{
    Access, Check, Interrupted, Local, Model, Pending, Receipt, Reply, Run, Settings, State, Stop,
    Summary,
};

const TOOLS: &[Check] = &[
    Check::Search,
    Check::Original,
    Check::Aggregate,
    Check::Counterexample,
];
const ATTEMPTS: u32 = 1;

#[derive(Clone, Copy, PartialEq)]
enum Response {
    Normal,
    Misread,
    Lost,
}

struct Trial {
    request: Request,
    model: Model,
    versions: [SourceRef; 3],
    differences: [Option<i32>; 3],
    response: Response,
    issued: u32,
}

impl Local for Trial {
    fn access(&self) -> Option<Access<'_>> {
        let id = |n| NonZeroU128::new(n).unwrap();
        let session = Session {
            actor_id: id(8),
            selected_business_id: id(0x4000_8000_0000_0000_0001),
            entry: Entry::Worker,
        };
        let grant = |operation| Grant {
            actor_id: session.actor_id,
            entry: session.entry,
            scope: policy::WorkScope {
                business_id: session.selected_business_id,
                work_id: id(0x4000_8000_0000_0000_0003),
                purpose: policy::Purpose::ClientOperations,
            },
            operation,
        };
        Some(Access {
            session,
            grant: Some(grant(Operation::RequestResearch)),
            read_grant: Some(grant(Operation::ReadWork)),
            request: &self.request,
            versions: &self.versions,
            checks: TOOLS,
            model_allowed: true,
            supported: std::slice::from_ref(&self.model),
            remaining: Some(ATTEMPTS - self.issued),
            limit: TOOLS.len() as u32 + ATTEMPTS,
        })
    }

    // この比較で提示した旧版・訂正版・受付の3件だけを、その順で参照する。
    fn accepts_search(&self, versions: &[SourceRef]) -> bool {
        versions == self.versions
    }

    fn check(&mut self, request: &Request, pending: &Pending) -> Result<Receipt, Interrupted> {
        assert_eq!(pending.versions, self.versions);
        Ok(Receipt {
            scope: request.scope(),
            request_id: request.request_id().unwrap(),
            check: pending.check,
            versions: pending.versions.clone(),
            conflict: false,
        })
    }

    fn summarize(&mut self, request: &Request, model: &Model, receipts: &[Receipt]) -> Reply {
        assert_eq!(model, &self.model);
        assert!(receipts.iter().map(|r| r.check).eq(TOOLS.iter().copied()));
        self.issued += 1;
        if self.response == Response::Lost {
            return Reply::Unknown;
        }
        let [old, current, intake] = self.differences;
        let [v1, v2, ledger] = self.versions;
        let (reading, cited) = match self.response {
            Response::Misread => (Some(0), vec![v1, ledger]),
            _ => (current, vec![v1, v2, ledger]),
        };
        let body = json!({
            "decision": "計測欠測",
            "facts": {"旧版計測差": old, "現行計測差": reading, "実受付差": intake},
            "evidence": cited,
            "hold_reason": "現行の計測停止",
            "next_checks": ["計測停止時刻"]
        });
        Reply::Finished(Summary {
            scope: request.scope(),
            request_id: request.request_id().unwrap(),
            citations: self.versions.to_vec(),
            body: body.to_string().try_into().unwrap(),
        })
    }
}

fn source(n: u32, revision: i32) -> SourceRef {
    SourceRef {
        source_id: Id::try_from(format!("00000000-0000-4000-8000-{n:012}")).unwrap(),
        revision: revision.try_into().unwrap(),
    }
}

fn trial(response: Response) -> Value {
    let mut request = Request::from_json(include_bytes!(
        "../../strait-contract/tests/fixtures/request_research.request.json"
    ))
    .unwrap();
    if let Request::RequestResearch { scope, .. } = &mut request {
        scope.purpose = Purpose::ClientOperations;
    }
    let mut local = Trial {
        request,
        model: Model {
            name: "fictional-model-1".to_owned().try_into().unwrap(),
            speed: "standard".to_owned().try_into().unwrap(),
            effort: "high".to_owned().try_into().unwrap(),
            paid: false,
        },
        versions: [source(51, 1), source(51, 2), source(52, 1)],
        differences: [Some(-8), None, Some(0)],
        response,
        issued: 0,
    };
    assert!(local.accepts_search(&local.versions));
    assert!(!local.accepts_search(&local.versions[1..]));
    let [old, current, intake] = local.versions;
    assert!(!local.accepts_search(&[current, old, intake]));
    assert!(!local.accepts_search(&[old, source(51, 3), intake]));
    let settings = Settings {
        request: None,
        business: None,
        default: local.model.clone(),
    };
    let mut run = Run::issue(
        local.request.clone(),
        local.versions.to_vec(),
        settings,
        &local,
    )
    .unwrap();
    for _ in TOOLS {
        let step = run.prepare(&local).unwrap().unwrap();
        assert_eq!(run.execute(&mut local, step).unwrap(), State::Ready);
    }

    let step = run.prepare(&local).unwrap().unwrap();
    let reserved = run.report(&local).unwrap();
    assert_eq!(reserved.state, State::Paused(Stop::ResultUnknown));
    assert_eq!((reserved.usage.model_calls, local.issued), (1, 0));
    run.execute(&mut local, step).unwrap();
    let report = run.advance(&mut local).unwrap();
    assert_eq!((report.usage.model_calls, local.issued), (1, 1));
    if response == Response::Lost {
        assert_eq!(report.state, State::Paused(Stop::ResultUnknown));
        assert!(report.summary.is_none());
    } else {
        assert_eq!(report.state, State::Complete);
        assert_eq!(report.summary.unwrap().citations, local.versions);
    }
    let tools: Vec<_> = report
        .receipts
        .iter()
        .map(|r| (format!("{:?}", r.check), 1))
        .collect();
    json!({
        "task": ["計測と受付の前期差", 1],
        "permissions": ["架空の顧客運用の閲覧と調査", 1],
        "materials": local.versions,
        "differences": local.differences,
        "tools": tools,
        "model": report.model.name,
        "settings": {
            "speed": report.model.speed, "effort": report.model.effort,
            "paid": report.model.paid.to_string(),
        },
        "usage": {"issued": local.issued},
        "limits": {"attempts": ATTEMPTS, "input_tokens": 2000, "output_tokens": 1000, "elapsed_ms": 8000},
        "body": report.summary.map(|s| s.body.as_str()),
    })
}

fn main() {
    let records = json!({
        "normal": trial(Response::Normal),
        "misread": trial(Response::Misread),
        "lost": trial(Response::Lost),
    });
    println!("{records}");
}
