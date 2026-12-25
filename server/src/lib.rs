mod access;
mod action;
mod contact;
mod discover;
mod exploration;
mod file_report;
mod folio;
mod intake;
mod local;
mod outcome;
mod receipt;
mod sales;
mod selection;
mod worker;
pub use discover::{find_sales, inspect_sales};
pub use file_report::web_file_report;
pub use local::{
    execute_local, execute_work, mcp_record_contact, mcp_record_enabled, mcp_save_enabled,
    web_action, web_api_allowed, web_contacts, web_context, web_intake, web_outcome,
};
pub use receipt::web_receipt;
pub use selection::web_selection;
pub use worker::run_local_research;

// 受領専用の固定計画と要求のバイト列を照合する。原文は DB に渡さない。
fn intake_fingerprint(input: &[u8]) -> [u8; 32] {
    use sha2::{Digest, Sha256};
    let mut hash = Sha256::new();
    hash.update(b"strait:local:client-operations:december:v1\0");
    hash.update(input);
    hash.finalize().into()
}
