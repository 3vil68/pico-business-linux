//! Steam process detection and launch. AGPL-3.0-or-later.
use std::{
    fs,
    os::unix::fs::MetadataExt,
    path::Path,
    sync::Mutex,
    time::{Duration, Instant},
};
const STEAMVR_URL: &str = "steam://rungameid/250820";

#[derive(Default)]
struct SteamProcesses {
    client: bool,
    server: bool,
}

impl SteamProcesses {
    fn observe(&mut self, comm: &str, exe: &Path) {
        // A launcher shell can have comm "steam" while its executable is bash.
        // An update can replace a binary while the old process is still alive.
        let Some(name) = exe.file_name().and_then(|n| n.to_str()) else {
            return;
        };
        if name.strip_suffix(" (deleted)").unwrap_or(name) != comm {
            return;
        }
        match comm {
            "steam" => self.client = true,
            "vrserver" => self.server = true,
            _ => {}
        }
    }

    fn current() -> std::io::Result<Self> {
        // A single scan works even when steam.pid is stale or absent during
        // a client restart. Only look up executables for our two candidates.
        let uid = fs::metadata("/proc/self")?.uid();
        let mut state = Self::default();
        for entry in fs::read_dir("/proc")?.flatten() {
            if !entry
                .file_name()
                .as_encoded_bytes()
                .iter()
                .all(u8::is_ascii_digit)
                || !entry.metadata().is_ok_and(|m| m.uid() == uid)
            {
                continue;
            }
            let dir = entry.path();
            let Ok(comm) = fs::read_to_string(dir.join("comm")) else {
                continue;
            };
            let comm = comm.trim_end();
            if matches!(comm, "steam" | "vrserver")
                && let Ok(exe) = fs::read_link(dir.join("exe"))
            {
                // Exited and zombie processes no longer have an exe link.
                state.observe(comm, &exe);
                if state.server && state.client {
                    break;
                }
            }
        }
        Ok(state)
    }

    fn launch_arg(&self) -> Option<&'static str> {
        // SteamVR can outlive Steam. The running server reconnects to a new
        // client by itself; requesting another copy of app 250820 can fail.
        match (self.server, self.client) {
            (true, true) => None,
            (true, false) => Some("-silent"),
            (false, _) => Some(STEAMVR_URL),
        }
    }
}

pub fn launch_once() {
    static LAST: Mutex<Option<Instant>> = Mutex::new(None);
    if std::env::var_os("PBS_NO_LAUNCH").is_some() {
        return;
    }
    let mut last = LAST.lock().unwrap();
    if last.is_some_and(|t| t.elapsed() < Duration::from_secs(30)) {
        return;
    }
    let arg = match SteamProcesses::current() {
        Ok(processes) => match processes.launch_arg() {
            Some(arg) => arg,
            None => return,
        },
        Err(e) => {
            tracing::warn!("Cannot check Steam processes: {e}");
            return;
        }
    };
    match std::process::Command::new("steam")
        .arg(arg)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
    {
        Ok(mut p) => {
            *last = Some(Instant::now());
            std::thread::spawn(move || {
                let _ = p.wait();
            });
            if arg == STEAMVR_URL {
                println!("PBS_STARTING_STEAMVR");
            } else {
                println!("PBS_STARTING_STEAM");
            }
        }
        Err(e) => tracing::error!("SteamVR: {e}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn steam_and_vrserver_can_restart_independently() {
        let mut state = SteamProcesses::default();
        assert_eq!(state.launch_arg(), Some(STEAMVR_URL));
        state.observe("steam", Path::new("/usr/bin/bash"));
        state.observe("steamwebhelper", Path::new("/runtime/steamwebhelper"));
        state.observe("vrserver", Path::new("/runtime/linux64/vrserver"));
        assert_eq!(state.launch_arg(), Some("-silent"));
        state.observe("steam", Path::new("/runtime/steamrt64/steam"));
        assert_eq!(state.launch_arg(), None);
        let mut client = SteamProcesses::default();
        client.observe("steam", Path::new("/runtime/steamrt64/steam (deleted)"));
        assert!(client.client);
        assert_eq!(client.launch_arg(), Some(STEAMVR_URL));
    }
}
