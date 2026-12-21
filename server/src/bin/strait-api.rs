use std::process::ExitCode;

use laravel::{Application, foundation::ApplicationBuilder};

fn configure() -> ApplicationBuilder {
    Application::configure().with_routing(|routing, _| {
        routing.health("/health");
    })
}

fn main() -> ExitCode {
    configure().run()
}

#[cfg(test)]
mod tests {
    use laravel::{Application, config::Env, testing::MakesHttpRequests};

    use super::configure;

    fn app() -> Application {
        configure()
            .replace_env(Env::from_iter([("APP_URL", "http://127.0.0.1:8000")]))
            .create()
    }

    #[laravel::test]
    async fn health_reports_application_up() {
        app()
            .get("/health")
            .header("host", "127.0.0.1:8000")
            .await
            .assert_ok()
            .assert_see("Application up");
    }

    #[laravel::test]
    async fn unknown_path_is_not_healthy() {
        app()
            .get("/unknown")
            .header("host", "127.0.0.1:8000")
            .await
            .assert_not_found();
    }

    #[laravel::test]
    async fn regular_request_rejects_an_untrusted_host() {
        app()
            .get("/unknown")
            .header("host", "untrusted.invalid")
            .await
            .assert_bad_request();
    }
}
