use std::process::ExitCode;

fn main() -> ExitCode {
    eprintln!("Strait worker cannot start: the database queue is not implemented yet.");
    ExitCode::FAILURE
}
