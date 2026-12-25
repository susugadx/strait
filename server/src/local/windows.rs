//! 本人専用の隔離試験。起動側が確保した Windows の一時 DB にだけ接続する。

use std::{
    ffi::OsString,
    net::{IpAddr, Ipv4Addr},
};

use strait_contract::ErrorCode::{self, Unavailable};
use tokio_postgres::{Client, Config, NoTls, Row, config::SslMode};

use super::{CONNECT_TIMEOUT, LAB_DB, LAB_KEYS, LAB_LOGIN, lab_config, setup_session};

const ADDRESS: IpAddr = IpAddr::V4(Ipv4Addr::LOCALHOST);

struct Lab {
    config: Config,
    port: u16,
    cluster: String,
}

fn lower_hex(value: &str, length: usize) -> bool {
    value.len() == length
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

impl Lab {
    fn read(get: impl Fn(&str) -> Option<OsString>) -> Result<Self, ErrorCode> {
        if get("STRAIT_SOCKET").is_some() {
            return Err(Unavailable);
        }
        let [port_key, password_key, cluster_key] = LAB_KEYS;
        let read = |key| {
            get(key)
                .and_then(|s| s.into_string().ok())
                .ok_or(Unavailable)
        };
        let raw = read(port_key)?;
        let port = raw.parse::<u16>().map_err(|_| Unavailable)?;
        let password = read(password_key)?;
        let cluster = read(cluster_key)?;
        if port < 1024
            || raw != port.to_string()
            || !lower_hex(&password, 64)
            || !lower_hex(&cluster, 32)
        {
            return Err(Unavailable);
        }
        let mut config = lab_config();
        config
            .hostaddr(ADDRESS)
            .port(port)
            .password(password)
            .ssl_mode(SslMode::Disable);
        Ok(Self {
            config,
            port,
            cluster,
        })
    }

    async fn initialize(&self, client: &Client) -> Result<(), ErrorCode> {
        let row = client
            .query_one(
                "SELECT pg_catalog.inet_server_addr(), pg_catalog.inet_server_port(),
                        pg_catalog.current_setting('cluster_name'),
                        SESSION_USER::pg_catalog.text, CURRENT_USER::pg_catalog.text,
                        pg_catalog.current_database()::pg_catalog.text,
                        pg_catalog.current_setting('server_version_num')::pg_catalog.int4",
                &[],
            )
            .await
            .map_err(|_| Unavailable)?;
        Server::read(&row).map_err(|_| Unavailable)?.verify(self)?;
        setup_session(client).await
    }

    async fn open(&self) -> Result<Client, ErrorCode> {
        let (client, mut connection) = self.config.connect(NoTls).await.map_err(|_| Unavailable)?;
        // 照合・初期化の途中で期限が切れたら、接続も同時に破棄する。
        tokio::select! {
            _ = &mut connection => return Err(Unavailable),
            result = self.initialize(&client) => result?,
        }
        tokio::spawn(async move {
            let _ = connection.await;
        });
        Ok(client)
    }
}

struct Server<'a> {
    address: IpAddr,
    port: i32,
    cluster: &'a str,
    login: &'a str,
    role: &'a str,
    database: &'a str,
    version: i32,
}

impl<'a> Server<'a> {
    fn read(row: &'a Row) -> Result<Self, tokio_postgres::Error> {
        Ok(Self {
            address: row.try_get(0)?,
            port: row.try_get(1)?,
            cluster: row.try_get(2)?,
            login: row.try_get(3)?,
            role: row.try_get(4)?,
            database: row.try_get(5)?,
            version: row.try_get(6)?,
        })
    }

    fn verify(&self, lab: &Lab) -> Result<(), ErrorCode> {
        if self.address != ADDRESS
            || self.port != i32::from(lab.port)
            || self.cluster != lab.cluster
            || self.login != LAB_LOGIN
            || self.role != LAB_LOGIN
            || self.database != LAB_DB
            || !(160000..170000).contains(&self.version)
        {
            return Err(Unavailable);
        }
        Ok(())
    }
}

pub(super) async fn connect(get: impl Fn(&str) -> Option<OsString>) -> Result<Client, ErrorCode> {
    let lab = Lab::read(get)?;
    tokio::time::timeout(CONNECT_TIMEOUT, lab.open())
        .await
        .map_err(|_| Unavailable)?
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(key: &str) -> Option<OsString> {
        match key {
            "STRAIT_LAB_PORT" => Some("25432".into()),
            "STRAIT_LAB_PASSWORD" => Some("0a".repeat(32).into()),
            "STRAIT_LAB_CLUSTER" => Some("1f".repeat(16).into()),
            _ => None,
        }
    }

    fn change(key: &str, value: Option<&str>) -> Result<Lab, ErrorCode> {
        Lab::read(|name| {
            if name == key {
                value.map(OsString::from)
            } else {
                fixture(name)
            }
        })
    }

    #[test]
    fn fixed_endpoint_and_explicit_port() {
        for port in [1024u16, 25432, 65535] {
            let lab = change("STRAIT_LAB_PORT", Some(&port.to_string())).unwrap();
            let config = lab.config;
            assert!(config.get_hosts().is_empty());
            let address: IpAddr = "127.0.0.1".parse().unwrap();
            assert_eq!(config.get_hostaddrs(), &[address]);
            assert_eq!(config.get_ports(), &[port]);
            assert_eq!(config.get_dbname(), Some("strait_lab"));
            assert_eq!(config.get_user(), Some("strait_local"));
            assert!(config.get_password() == Some("0a".repeat(32).as_bytes()));
        }
    }

    #[test]
    fn reject_incomplete_mixed_or_noncanonical_settings() {
        for key in LAB_KEYS {
            assert!(matches!(change(key, None), Err(Unavailable)));
            assert!(matches!(change(key, Some("")), Err(Unavailable)));
        }
        assert!(matches!(
            change("STRAIT_SOCKET", Some("")),
            Err(Unavailable)
        ));
        for bad in ["1023", "65536", "05432", "+5432", "5432 ", "5432,5433"] {
            let result = change("STRAIT_LAB_PORT", Some(bad));
            assert!(matches!(result, Err(Unavailable)));
        }
        for (key, width) in [("STRAIT_LAB_PASSWORD", 64), ("STRAIT_LAB_CLUSTER", 32)] {
            for bad in [
                "a".repeat(width - 1),
                "a".repeat(width + 1),
                "A".repeat(width),
                "g".repeat(width),
            ] {
                assert!(matches!(change(key, Some(&bad)), Err(Unavailable)));
            }
        }
    }

    #[tokio::test]
    async fn invalid_settings_return_only_the_public_error() {
        use strait_contract::Response;
        let result = connect(|key| match key {
            "STRAIT_LAB_PASSWORD" => Some("invalid-lab-credential".into()),
            _ => fixture(key),
        })
        .await;
        let Err(code) = result else {
            panic!("不正な設定で接続した");
        };
        let response = serde_json::to_value(Response::Error { code }).unwrap();
        let expected = serde_json::json!({"status":"error","code":"unavailable"});
        assert_eq!(response, expected);
    }

    #[test]
    fn require_the_expected_server_before_changing_role() {
        let lab = Lab::read(fixture).unwrap();
        let cluster = "1f".repeat(16);
        let different = "2e".repeat(16);
        let server = Server {
            address: "127.0.0.1".parse().unwrap(),
            port: 25432,
            cluster: &cluster,
            login: "strait_local",
            role: "strait_local",
            database: "strait_lab",
            version: 160000,
        };
        assert_eq!(server.verify(&lab), Ok(()));
        let patch = Server {
            version: 160015,
            ..server
        };
        assert_eq!(patch.verify(&lab), Ok(()));
        for wrong in [
            Server {
                address: "::1".parse().unwrap(),
                ..server
            },
            Server {
                address: "127.0.0.2".parse().unwrap(),
                ..server
            },
            Server {
                port: 25433,
                ..server
            },
            Server {
                cluster: &different,
                ..server
            },
            Server {
                login: "other",
                ..server
            },
            Server {
                role: "strait_app",
                ..server
            },
            Server {
                database: "other",
                ..server
            },
            Server {
                version: 150015,
                ..server
            },
            Server {
                version: 170000,
                ..server
            },
        ] {
            assert_eq!(wrong.verify(&lab), Err(Unavailable));
        }
    }
}
