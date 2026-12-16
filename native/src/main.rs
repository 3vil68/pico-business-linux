// SPDX-License-Identifier: AGPL-3.0-or-later
use clap::{ArgGroup, Parser, ValueEnum};
use pico_connect_linux::{legacy_host, vr::steamvr_install};
use std::net::Ipv4Addr;

#[derive(Clone, Copy, ValueEnum)]
enum Codec {
    H264,
    H265,
}

#[derive(Parser)]
#[command(about = "Linux host for PICO Neo3 Pro and Business Streaming 1.2.10",
    group(ArgGroup::new("operation").required(true).args(["legacy_peer","install_steamvr","unregister_steamvr"])))]
struct Args {
    /// Headset selected by the local WLAN launcher
    #[arg(long)]
    legacy_peer: Option<Ipv4Addr>,
    /// Install and register the user-local OpenVR driver
    #[arg(long)]
    install_steamvr: bool,
    /// Remove the driver's OpenVR registration, preserving files
    #[arg(long)]
    unregister_steamvr: bool,
    #[arg(long, default_value="vaapi", value_parser=["vaapi"], requires="legacy_peer")]
    encoder: String,
    #[arg(long, value_enum, default_value = "h265", requires = "legacy_peer")]
    codec: Codec,
    /// Combined bitrate in kbit/s
    #[arg(long, visible_alias="bitrate", default_value_t=60000, requires="legacy_peer", value_parser=clap::value_parser!(u32).range(8000..=100000))]
    vr_bitrate: u32,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_ansi(false)
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "pico_connect_linux=info".into()),
        )
        .init();
    let args = Args::parse();
    if args.install_steamvr {
        steamvr_install::write_driver_config(1920, 72)?;
        println!("{}", steamvr_install::install_and_register_steamvr()?);
    } else if args.unregister_steamvr {
        println!("{}", steamvr_install::unregister_steamvr()?);
    } else if let Some(peer) = args.legacy_peer {
        legacy_host::start(peer, args.vr_bitrate, matches!(args.codec, Codec::H265)).await?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn launcher_options() {
        for arg in ["--install-steamvr", "--unregister-steamvr"] {
            assert!(Args::try_parse_from(["pbs-wlan", arg]).is_ok());
        }
        let args = Args::try_parse_from([
            "pbs-wlan",
            "--legacy-peer",
            "127.0.0.1",
            "--codec",
            "h264",
            "--encoder",
            "vaapi",
            "--vr-bitrate",
            "45000",
        ])
        .unwrap();
        assert_eq!(args.vr_bitrate, 45000);
        assert!(Args::try_parse_from(["pbs-wlan"]).is_err());
        assert!(
            Args::try_parse_from(["pbs-wlan", "--install-steamvr", "--unregister-steamvr"])
                .is_err()
        );
        assert!(
            Args::try_parse_from([
                "pbs-wlan",
                "--legacy-peer",
                "127.0.0.1",
                "--vr-bitrate",
                "7000"
            ])
            .is_err()
        );
    }
}
