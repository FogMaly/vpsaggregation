//! FogNAS frozen wire protocol, v2 capability auth, dual-hasher (BLAKE3 + SHA-256),
//! FGMB streaming micro-bundle codec, and control-plane schemas.

pub mod auth;
pub mod bundle;
pub mod error;
pub mod hash;
pub mod schema;

pub use error::ProtoError;

/// Parse whether the caller explicitly opted into system / env HTTP(S) proxies.
pub fn parse_proxy_flag(raw: Option<&str>) -> bool {
    raw.map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
        .unwrap_or(false)
}

/// Default direct (`no_proxy`) so local VPN/proxy tools don't accidentally bottleneck transfers;
/// set `FOGNAS_USE_SYSTEM_PROXY=1` when the network actually requires an HTTP(S) proxy.
pub fn use_system_proxy() -> bool {
    parse_proxy_flag(std::env::var("FOGNAS_USE_SYSTEM_PROXY").ok().as_deref())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn proxy_flag_defaults_direct_and_respects_truthy_values() {
        assert!(!parse_proxy_flag(None));
        assert!(!parse_proxy_flag(Some("")));
        assert!(!parse_proxy_flag(Some("0")));
        assert!(!parse_proxy_flag(Some("false")));
        assert!(parse_proxy_flag(Some("1")));
        assert!(parse_proxy_flag(Some("TRUE")));
        assert!(parse_proxy_flag(Some(" yes ")));
        assert!(parse_proxy_flag(Some("on")));
    }
}
