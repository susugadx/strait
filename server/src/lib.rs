mod access;
mod action;
mod contact;
mod folio;
mod local;
mod outcome;
mod receipt;
mod sales;
mod worker;
pub use local::{
    execute_local, execute_work, mcp_save_enabled, web_action, web_contacts, web_context,
    web_outcome,
};
pub use receipt::web_receipt;
pub use worker::run_local_research;
