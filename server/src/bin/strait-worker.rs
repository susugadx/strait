use std::{
    env,
    io::{self, Write},
    process::ExitCode,
};

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let mut args = env::args_os().skip(1);
    let Some(mode) = args.next() else {
        let _ = writeln!(
            io::stderr(),
            "Strait worker cannot start: the database queue is not implemented yet."
        );
        return ExitCode::FAILURE;
    };
    if mode != "--local-research" || args.next().is_some() {
        return failure();
    }
    if strait_server::run_local_research().await.is_err() {
        return failure();
    }
    match io::stdout().write_all(b"done\n") {
        Ok(()) => ExitCode::SUCCESS,
        Err(_) => failure(),
    }
}

fn failure() -> ExitCode {
    let _ = writeln!(io::stderr(), "Strait worker failed.");
    ExitCode::FAILURE
}
