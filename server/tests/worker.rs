use std::process::Command;

#[test]
fn worker_reports_unavailable_queue_and_fails() {
    let output = Command::new(env!("CARGO_BIN_EXE_strait-worker"))
        .output()
        .expect("worker binary starts");

    assert_eq!(output.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&output.stderr).contains("database queue is not implemented"));
}
