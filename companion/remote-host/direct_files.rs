//! Pearnly: file pieces over the direct (peer-to-peer) link.
//!
//! Upstream always sends file bytes to a browser through the relay, even when the picture goes peer to peer.
//! A small piece (at most `MAX_PIECE`) travels instead as terminal data with the reserved terminal number `TERM`,
//! which already follows whichever link is in use. Layout, big-endian, the same as upstream's file stream:
//! direction u8, id length u16, id, path length u16, path, offset u64, total u64, body length u64, body.

use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use crate::fs_service::{resolve_safe_path, FsPolicy};
use crate::protocol::pb;
use crate::signed_in_user::for_path;

pub const TERM: u32 = u32::MAX;
pub const MAX_PIECE: u64 = 256 * 1024;

struct Piece<'a> {
    id: String,
    path: String,
    offset: u64,
    total: u64,
    body: &'a [u8],
}

fn part_of(path: &Path) -> PathBuf {
    let mut name = path.as_os_str().to_os_string();
    name.push(".cc-part");
    PathBuf::from(name)
}

fn parse(mut data: &[u8]) -> Option<Piece<'_>> {
    fn cut<'a>(data: &mut &'a [u8], size: usize) -> Option<&'a [u8]> {
        let (head, rest) = (data.get(..size)?, data.get(size..)?);
        *data = rest;
        Some(head)
    }
    fn text(data: &mut &[u8]) -> Option<String> {
        let size = u16::from_be_bytes(cut(data, 2)?.try_into().ok()?) as usize;
        String::from_utf8(cut(data, size)?.to_vec()).ok()
    }
    fn number(data: &mut &[u8]) -> Option<u64> {
        Some(u64::from_be_bytes(cut(data, 8)?.try_into().ok()?))
    }
    if cut(&mut data, 1)? != [0] {
        return None;
    }
    let (id, path) = (text(&mut data)?, text(&mut data)?);
    let (offset, total, size) = (number(&mut data)?, number(&mut data)?, number(&mut data)?);
    if size > MAX_PIECE || size != data.len() as u64 || offset.checked_add(size)? > total {
        return None;
    }
    Some(Piece { id, path, offset, total, body: data })
}

fn store(policy: &FsPolicy, piece: &Piece<'_>) -> Result<(), String> {
    let path = resolve_safe_path(policy, &piece.path, false)?;
    let part = part_of(&path);
    // A resumed piece needs the bytes before it: never leave a hole.
    let mut file = if piece.offset == 0 {
        std::fs::File::create(&part)
    } else {
        std::fs::OpenOptions::new().write(true).open(&part)
    }
    .map_err(|e| format!("open failed: {e}"))?;
    if file.metadata().map_err(|e| format!("stat failed: {e}"))?.len() < piece.offset {
        return Err("the partial file is too short".into());
    }
    file.seek(SeekFrom::Start(piece.offset))
        .and_then(|_| file.write_all(piece.body))
        .and_then(|_| file.flush())
        .map_err(|e| format!("write failed: {e}"))?;
    drop(file);
    if piece.offset + piece.body.len() as u64 == piece.total {
        std::fs::rename(&part, &path).map_err(|e| format!("rename failed: {e}"))?;
    }
    Ok(())
}

/// One uploaded piece: written before the answer says so. `None` when the message is not a piece at all.
pub fn take(policy: &FsPolicy, data: &[u8]) -> Option<pb::FileTransferProgress> {
    let piece = parse(data)?;
    let error = for_path(&piece.path, || store(policy, &piece)).err().unwrap_or_default();
    Some(pb::FileTransferProgress {
        transfer_id: piece.id.clone(),
        direction: 0,
        remote_path: piece.path.clone(),
        filename: String::new(),
        total_bytes: piece.total,
        transferred_bytes: piece.offset + piece.body.len() as u64,
        offset: piece.offset,
        state: if error.is_empty() { 0 } else { 3 },
        error,
        link_mode: "webrtc".into(),
    })
}

/// A download that could not start or stopped half way: the phone says why instead of waiting.
pub fn failed(id: &str, why: &str) -> pb::FileTransferProgress {
    pb::FileTransferProgress {
        transfer_id: id.to_string(),
        direction: 1,
        remote_path: String::new(),
        filename: String::new(),
        total_bytes: 0,
        transferred_bytes: 0,
        offset: 0,
        state: 3,
        error: why.to_string(),
        link_mode: String::new(),
    }
}

/// One piece of a file for the phone.
pub fn give(path: &Path, id: &str, offset: u64, total: u64, max: u64) -> std::io::Result<Vec<u8>> {
    let mut file = for_path(path, || std::fs::File::open(path))?;
    file.seek(SeekFrom::Start(offset))?;
    let mut body = Vec::new();
    file.take(max.min(MAX_PIECE)).read_to_end(&mut body)?;
    let mut out = vec![1u8];
    for text in [id, ""] {
        out.extend_from_slice(&(text.len() as u16).to_be_bytes());
        out.extend_from_slice(text.as_bytes());
    }
    for number in [offset, total, body.len() as u64] {
        out.extend_from_slice(&number.to_be_bytes());
    }
    out.extend_from_slice(&body);
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn piece(path: &str, offset: u64, total: u64, body: &[u8]) -> Vec<u8> {
        let mut out = vec![0u8];
        for text in ["id", path] {
            out.extend_from_slice(&(text.len() as u16).to_be_bytes());
            out.extend_from_slice(text.as_bytes());
        }
        for number in [offset, total, body.len() as u64] {
            out.extend_from_slice(&number.to_be_bytes());
        }
        out.extend_from_slice(body);
        out
    }

    #[test]
    fn pieces_join_and_only_the_last_one_replaces_the_file() {
        let dir = std::env::temp_dir().join(format!("cc-direct-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("a.txt");
        std::fs::write(&path, b"before").unwrap();
        let name = path.to_string_lossy().to_string();
        let policy = FsPolicy { enabled: true, ..Default::default() };
        assert_eq!(take(&policy, &piece(&name, 0, 6, b"abc")).unwrap().state, 0);
        assert_eq!(std::fs::read(&path).unwrap(), b"before");
        assert_eq!(take(&policy, &piece(&name, 5, 6, b"x")).unwrap().state, 3);
        assert_eq!(take(&policy, &piece(&name, 3, 6, b"def")).unwrap().state, 0);
        assert_eq!(std::fs::read(&path).unwrap(), b"abcdef");
        assert!(take(&policy, &piece(&name, 4, 6, b"xyz")).is_none());
        assert!(take(&policy, &piece(&name, 0, 6, b"x")[..20]).is_none());
        let sent = give(&path, "id", 2, 6, 3).unwrap();
        assert_eq!(&sent[sent.len() - 3..], b"cde");
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
