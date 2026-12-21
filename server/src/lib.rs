mod access;
mod action;
mod contact;
mod folio;
mod local;
mod sales;
mod worker;
pub use local::{
    execute_local, execute_work, mcp_save_enabled, web_action, web_contacts, web_context,
};
pub use worker::run_local_research;
