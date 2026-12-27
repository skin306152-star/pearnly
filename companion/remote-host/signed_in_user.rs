//! Pearnly: files as the signed-in Windows user sees them.
//!
//! The host runs as SYSTEM, which has no desktop of its own and cannot see the user's mapped drives. Folders the
//! phone starts from are the user's; a path only the user can reach (a mapped or network drive) is opened as the user.

use std::path::{Path, PathBuf};

/// `\\?\C:\x` → `C:\x`, `\\?\UNC\server\share` → `\\server\share`: what people know, and what Windows accepts back.
pub fn plain(path: PathBuf) -> PathBuf {
    let text = path.to_string_lossy();
    if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
        return PathBuf::from(format!(r"\\{rest}"));
    }
    match text.strip_prefix(r"\\?\") {
        Some(rest) if rest.as_bytes().get(1) == Some(&b':') && rest.len() < 240 => PathBuf::from(rest),
        _ => path,
    }
}

pub fn canonical(path: impl AsRef<Path>) -> std::io::Result<PathBuf> {
    std::fs::canonicalize(path).map(plain)
}

#[cfg(not(windows))]
mod system {
    use std::path::{Path, PathBuf};

    pub fn for_path<T>(_path: impl AsRef<Path>, work: impl FnOnce() -> T) -> T {
        work()
    }
    pub fn drives() -> u32 {
        0
    }
    pub fn home() -> Option<PathBuf> {
        dirs::home_dir()
    }
    pub fn desktop() -> Option<PathBuf> {
        dirs::desktop_dir()
    }
    pub fn downloads() -> Option<PathBuf> {
        dirs::download_dir()
    }
    pub fn documents() -> Option<PathBuf> {
        dirs::document_dir()
    }
}

#[cfg(windows)]
mod system {
    use std::cell::Cell;
    use std::path::{Path, PathBuf};

    use windows_sys::core::GUID;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::Security::{ImpersonateLoggedOnUser, RevertToSelf};
    use windows_sys::Win32::Storage::FileSystem::GetLogicalDrives;
    use windows_sys::Win32::System::Com::CoTaskMemFree;
    use windows_sys::Win32::System::RemoteDesktop::{ProcessIdToSessionId, WTSQueryUserToken};
    use windows_sys::Win32::UI::Shell::{
        FOLDERID_Desktop, FOLDERID_Documents, FOLDERID_Downloads, FOLDERID_Profile, SHGetKnownFolderPath,
    };

    thread_local!(static AS_USER: Cell<bool> = const { Cell::new(false) });

    struct Token(HANDLE);
    impl Drop for Token {
        fn drop(&mut self) {
            unsafe { CloseHandle(self.0) };
        }
    }

    /// The user signed in to the session this host serves; none at the sign-in screen.
    fn token() -> Option<Token> {
        let (mut session, mut found) = (0u32, std::ptr::null_mut());
        unsafe {
            (ProcessIdToSessionId(std::process::id(), &mut session) != 0
                && WTSQueryUserToken(session, &mut found) != 0)
                .then(|| Token(found))
        }
    }

    struct Back;
    impl Drop for Back {
        fn drop(&mut self) {
            AS_USER.set(false);
            // Going on with someone else's rights would be worse than stopping.
            if unsafe { RevertToSelf() } == 0 {
                std::process::abort();
            }
        }
    }

    fn as_user<T>(work: impl FnOnce() -> T) -> T {
        if AS_USER.get() {
            return work();
        }
        let Some(user) = token() else { return work() };
        if unsafe { ImpersonateLoggedOnUser(user.0) } == 0 {
            return work();
        }
        AS_USER.set(true);
        let _back = Back;
        work()
    }

    fn only_for_user(path: &Path) -> bool {
        let text = path.to_string_lossy();
        let bytes = text.as_bytes();
        if bytes.len() >= 2 && bytes[1] == b':' && bytes[0].is_ascii_alphabetic() {
            let bit = 1u32 << (bytes[0].to_ascii_uppercase() - b'A');
            return unsafe { GetLogicalDrives() } & bit == 0;
        }
        text.starts_with(r"\\") && !text.starts_with(r"\\.\") && (!text.starts_with(r"\\?\") || text.starts_with(r"\\?\UNC\"))
    }

    /// Runs `work` as the user when only the user can reach `path`.
    pub fn for_path<T>(path: impl AsRef<Path>, work: impl FnOnce() -> T) -> T {
        if AS_USER.get() || !only_for_user(path.as_ref()) {
            return work();
        }
        as_user(work)
    }

    /// Drive letters the user has (bit 0 = A), asked without touching the drives: an unreachable server must not stall.
    pub fn drives() -> u32 {
        as_user(|| unsafe { GetLogicalDrives() })
    }

    fn known(folder: &GUID) -> Option<PathBuf> {
        let user = token()?;
        let mut found = std::ptr::null_mut();
        let code = unsafe { SHGetKnownFolderPath(folder, 0, user.0, &mut found) };
        if found.is_null() {
            return None;
        }
        let text = unsafe {
            let size = (0..).take_while(|&i| *found.add(i) != 0).count();
            let text = String::from_utf16_lossy(std::slice::from_raw_parts(found, size));
            CoTaskMemFree(found.cast());
            text
        };
        (code == 0).then(|| PathBuf::from(text))
    }
    pub fn home() -> Option<PathBuf> {
        known(&FOLDERID_Profile).or_else(dirs::home_dir)
    }
    pub fn desktop() -> Option<PathBuf> {
        known(&FOLDERID_Desktop)
    }
    pub fn downloads() -> Option<PathBuf> {
        known(&FOLDERID_Downloads)
    }
    pub fn documents() -> Option<PathBuf> {
        known(&FOLDERID_Documents)
    }
}

pub use system::*;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_read_the_way_people_write_them() {
        for (raw, shown) in [
            (r"\\?\C:\ACCOUNT", r"C:\ACCOUNT"),
            (r"\\?\UNC\server\share\a", r"\\server\share\a"),
            (r"\\?\Volume{1}\a", r"\\?\Volume{1}\a"),
            ("/tmp/a", "/tmp/a"),
        ] {
            assert_eq!(plain(PathBuf::from(raw)), PathBuf::from(shown));
        }
    }
}
