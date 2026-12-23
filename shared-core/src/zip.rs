//! Minimal ZIP container reader/writer for migration packages (issue #13).
//!
//! No external `zip` crate is available offline, so this module implements the
//! subset of PKZIP 2.0 we need: STORE (0) and DEFLATE (8), UTF-8 names, CRC-32
//! verified on read, strict central-directory parsing, no encryption and no
//! data descriptors on write. ZIP64 / multi-disk archives are rejected with a
//! clear error instead of being misread.

use std::collections::BTreeSet;
use std::fs::File;
use std::io::{BufWriter, Read, Write};
use std::path::Path;

const SIG_LOCAL: [u8; 4] = [0x50, 0x4b, 0x03, 0x04];
const SIG_CENTRAL: [u8; 4] = [0x50, 0x4b, 0x01, 0x02];
const SIG_EOCD: [u8; 4] = [0x50, 0x4b, 0x05, 0x06];
const FLAG_UTF8: u16 = 0x0800;
const METHOD_STORE: u16 = 0;
const METHOD_DEFLATE: u16 = 8;
/// Fixed DOS timestamp (1980-01-01 00:00:00) keeps exported archives byte-stable.
const DOS_TIME: u16 = 0;
const DOS_DATE: u16 = 0x0021;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ZipError {
    /// The bytes are not a readable ZIP archive.
    NotZip(String),
    /// The archive uses a feature this reader does not support (ZIP64, encrypted, ...).
    Unsupported(String),
    /// A member failed CRC-32 or size verification (corrupted data).
    Corrupted(String),
    /// I/O failure while writing or reading.
    Io(String),
}

impl std::fmt::Display for ZipError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ZipError::NotZip(m) => write!(f, "{m}"),
            ZipError::Unsupported(m) => write!(f, "{m}"),
            ZipError::Corrupted(m) => write!(f, "{m}"),
            ZipError::Io(m) => write!(f, "{m}"),
        }
    }
}

// ------------------------------------------------------------------ writer

struct CentralRecord {
    name: String,
    method: u16,
    crc32: u32,
    compressed_size: u64,
    uncompressed_size: u64,
    local_offset: u64,
}

pub struct ZipWriter<W: Write> {
    inner: W,
    offset: u64,
    records: Vec<CentralRecord>,
    names: BTreeSet<String>,
}

impl<W: Write> ZipWriter<W> {
    pub fn new(inner: W) -> Self {
        Self { inner, offset: 0, records: Vec::new(), names: BTreeSet::new() }
    }

    fn write_all(&mut self, bytes: &[u8]) -> Result<(), ZipError> {
        self.inner.write_all(bytes).map_err(|e| ZipError::Io(e.to_string()))?;
        self.offset += bytes.len() as u64;
        Ok(())
    }

    fn check_name(&mut self, name: &str, size: u64) -> Result<(), ZipError> {
        if name.is_empty() || name.len() > u16::MAX as usize {
            return Err(ZipError::Io(format!("zip 条目名非法：{name:?}")));
        }
        if !self.names.insert(name.to_string()) {
            return Err(ZipError::Io(format!("zip 条目名重复：{name}")));
        }
        if size > u32::MAX as u64 || self.offset > u32::MAX as u64 {
            return Err(ZipError::Unsupported(format!("条目过大，超出经典 ZIP 限制：{name}")));
        }
        Ok(())
    }

    fn write_local_header(
        &mut self,
        name: &str,
        method: u16,
        crc32: u32,
        compressed_size: u64,
        uncompressed_size: u64,
    ) -> Result<(), ZipError> {
        let name_bytes = name.as_bytes();
        let mut header = Vec::with_capacity(30 + name_bytes.len());
        header.extend_from_slice(&SIG_LOCAL);
        header.extend_from_slice(&20u16.to_le_bytes()); // version needed
        header.extend_from_slice(&FLAG_UTF8.to_le_bytes());
        header.extend_from_slice(&method.to_le_bytes());
        header.extend_from_slice(&DOS_TIME.to_le_bytes());
        header.extend_from_slice(&DOS_DATE.to_le_bytes());
        header.extend_from_slice(&crc32.to_le_bytes());
        header.extend_from_slice(&(compressed_size as u32).to_le_bytes());
        header.extend_from_slice(&(uncompressed_size as u32).to_le_bytes());
        header.extend_from_slice(&(name_bytes.len() as u16).to_le_bytes());
        header.extend_from_slice(&0u16.to_le_bytes()); // extra length
        header.extend_from_slice(name_bytes);
        self.write_all(&header)
    }

    /// Add an in-memory member. Text entries can be DEFLATE-compressed.
    pub fn add_bytes(&mut self, name: &str, data: &[u8], deflate: bool) -> Result<(), ZipError> {
        self.check_name(name, data.len() as u64)?;
        let crc32 = crc32fast::hash(data);
        let method = if deflate { METHOD_DEFLATE } else { METHOD_STORE };
        let payload: Vec<u8> = if deflate {
            use flate2::write::DeflateEncoder;
            use flate2::Compression;
            let mut encoder = DeflateEncoder::new(Vec::new(), Compression::new(6));
            encoder.write_all(data).map_err(|e| ZipError::Io(e.to_string()))?;
            encoder.finish().map_err(|e| ZipError::Io(e.to_string()))?
        } else {
            data.to_vec()
        };
        let local_offset = self.offset;
        self.write_local_header(name, method, crc32, payload.len() as u64, data.len() as u64)?;
        self.write_all(&payload)?;
        self.records.push(CentralRecord {
            name: name.to_string(),
            method,
            crc32,
            compressed_size: payload.len() as u64,
            uncompressed_size: data.len() as u64,
            local_offset,
        });
        Ok(())
    }

    /// Add a file member (always STORE). Size and CRC-32 come from a prior
    /// hashing pass so the manifest can list them before any byte is written.
    pub fn add_file_stored(
        &mut self,
        name: &str,
        path: &Path,
        size: u64,
        crc32: u32,
    ) -> Result<(), ZipError> {
        self.check_name(name, size)?;
        let local_offset = self.offset;
        self.write_local_header(name, METHOD_STORE, crc32, size, size)?;
        let mut file = File::open(path).map_err(|e| ZipError::Io(format!("{}: {e}", path.display())))?;
        let mut buf = vec![0u8; 64 * 1024];
        let mut copied: u64 = 0;
        loop {
            let n = file.read(&mut buf).map_err(|e| ZipError::Io(format!("{}: {e}", path.display())))?;
            if n == 0 {
                break;
            }
            self.write_all(&buf[..n])?;
            copied += n as u64;
        }
        if copied != size {
            return Err(ZipError::Io(format!(
                "文件在打包过程中发生变化：{}（预期 {size} 字节，实际 {copied} 字节）",
                path.display()
            )));
        }
        self.records.push(CentralRecord {
            name: name.to_string(),
            method: METHOD_STORE,
            crc32,
            compressed_size: size,
            uncompressed_size: size,
            local_offset,
        });
        Ok(())
    }

    /// Write the central directory + end-of-central-directory record.
    pub fn finish(mut self) -> Result<W, ZipError> {
        let cd_offset = self.offset;
        let mut central = Vec::new();
        for rec in &self.records {
            let name_bytes = rec.name.as_bytes();
            central.extend_from_slice(&SIG_CENTRAL);
            central.extend_from_slice(&20u16.to_le_bytes()); // version made by
            central.extend_from_slice(&20u16.to_le_bytes()); // version needed
            central.extend_from_slice(&FLAG_UTF8.to_le_bytes());
            central.extend_from_slice(&rec.method.to_le_bytes());
            central.extend_from_slice(&DOS_TIME.to_le_bytes());
            central.extend_from_slice(&DOS_DATE.to_le_bytes());
            central.extend_from_slice(&rec.crc32.to_le_bytes());
            central.extend_from_slice(&(rec.compressed_size as u32).to_le_bytes());
            central.extend_from_slice(&(rec.uncompressed_size as u32).to_le_bytes());
            central.extend_from_slice(&(name_bytes.len() as u16).to_le_bytes());
            central.extend_from_slice(&0u16.to_le_bytes()); // extra length
            central.extend_from_slice(&0u16.to_le_bytes()); // comment length
            central.extend_from_slice(&0u16.to_le_bytes()); // disk number start
            central.extend_from_slice(&0u16.to_le_bytes()); // internal attributes
            central.extend_from_slice(&0u32.to_le_bytes()); // external attributes
            central.extend_from_slice(&(rec.local_offset as u32).to_le_bytes());
            central.extend_from_slice(name_bytes);
        }
        self.write_all(&central)?;
        let count = self.records.len();
        if count > u16::MAX as usize || self.offset > u32::MAX as u64 {
            return Err(ZipError::Unsupported("迁移包条目过多或过大，超出经典 ZIP 限制".to_string()));
        }
        let mut eocd = Vec::with_capacity(22);
        eocd.extend_from_slice(&SIG_EOCD);
        eocd.extend_from_slice(&0u16.to_le_bytes()); // this disk
        eocd.extend_from_slice(&0u16.to_le_bytes()); // cd start disk
        eocd.extend_from_slice(&(count as u16).to_le_bytes());
        eocd.extend_from_slice(&(count as u16).to_le_bytes());
        eocd.extend_from_slice(&(central.len() as u32).to_le_bytes());
        eocd.extend_from_slice(&(cd_offset as u32).to_le_bytes());
        eocd.extend_from_slice(&0u16.to_le_bytes()); // comment length
        self.write_all(&eocd)?;
        self.inner.flush().map_err(|e| ZipError::Io(e.to_string()))?;
        Ok(self.inner)
    }
}

/// Convenience: write a ZIP straight to a file path (buffered).
pub fn write_zip_file(entries: &[(String, ZipBody)], path: &Path) -> Result<(), ZipError> {
    let file = File::create(path).map_err(|e| ZipError::Io(format!("{}: {e}", path.display())))?;
    let mut writer = ZipWriter::new(BufWriter::new(file));
    for (name, body) in entries {
        match body {
            ZipBody::Bytes { data, deflate } => writer.add_bytes(name, data, *deflate)?,
            ZipBody::File { path: src, size, crc32 } => writer.add_file_stored(name, src, *size, *crc32)?,
        }
    }
    let buffered = writer.finish()?;
    let file = buffered.into_inner().map_err(|e| ZipError::Io(e.to_string()))?;
    file.sync_all().map_err(|e| ZipError::Io(e.to_string()))?;
    Ok(())
}

pub enum ZipBody<'a> {
    Bytes { data: &'a [u8], deflate: bool },
    File { path: &'a Path, size: u64, crc32: u32 },
}

// ------------------------------------------------------------------ reader

#[derive(Debug, Clone)]
pub struct ZipMember {
    pub name: String,
    pub method: u16,
    pub crc32: u32,
    pub compressed_size: u64,
    pub uncompressed_size: u64,
    pub local_header_offset: u64,
}

pub struct ZipArchive {
    data: Vec<u8>,
    members: Vec<ZipMember>,
}

fn read_u16(data: &[u8], offset: usize) -> Option<u16> {
    data.get(offset..offset + 2).map(|b| u16::from_le_bytes([b[0], b[1]]))
}

fn read_u32(data: &[u8], offset: usize) -> Option<u32> {
    data.get(offset..offset + 4).map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

impl ZipArchive {
    /// Parse a ZIP archive from memory, verifying its central directory and
    /// rejecting duplicate / unsafe member names.
    pub fn open(data: Vec<u8>) -> Result<Self, ZipError> {
        if data.len() < 22 {
            return Err(ZipError::NotZip("文件太小，不是有效的 zip 归档".to_string()));
        }
        // Locate EOCD: scan backwards over at most 64 KiB + 22 bytes.
        let min_pos = data.len().saturating_sub(22 + 0xFFFF);
        let mut eocd_pos: Option<usize> = None;
        let mut pos = data.len() - 22;
        loop {
            if &data[pos..pos + 4] == SIG_EOCD {
                let comment_len = read_u16(&data, pos + 20).unwrap_or(0) as usize;
                if pos + 22 + comment_len == data.len() {
                    eocd_pos = Some(pos);
                    break;
                }
            }
            if pos == min_pos {
                break;
            }
            pos -= 1;
        }
        let eocd = eocd_pos.ok_or_else(|| ZipError::NotZip("未找到 zip 结束记录（文件可能损坏或被截断）".to_string()))?;
        let this_disk = read_u16(&data, eocd + 4).unwrap_or(1);
        let cd_disk = read_u16(&data, eocd + 6).unwrap_or(1);
        let entries_this_disk = read_u16(&data, eocd + 8).unwrap_or(0) as usize;
        let entries_total = read_u16(&data, eocd + 10).unwrap_or(0) as usize;
        let cd_size = read_u32(&data, eocd + 12).unwrap_or(0) as usize;
        let cd_offset = read_u32(&data, eocd + 16).unwrap_or(0) as usize;
        if this_disk != 0 || cd_disk != 0 || entries_this_disk != entries_total {
            return Err(ZipError::Unsupported("不支持分卷 zip 归档".to_string()));
        }
        if entries_total == 0xFFFF || cd_offset == 0xFFFF_FFFF || cd_size == 0xFFFF_FFFF {
            return Err(ZipError::Unsupported("不支持 ZIP64 归档".to_string()));
        }
        if cd_offset.checked_add(cd_size).map(|end| end > eocd).unwrap_or(true) {
            return Err(ZipError::NotZip("zip 中央目录越界（文件可能被截断）".to_string()));
        }
        let mut members = Vec::with_capacity(entries_total);
        let mut seen: BTreeSet<String> = BTreeSet::new();
        let mut cursor = cd_offset;
        for _ in 0..entries_total {
            if read_u32(&data, cursor) != Some(u32::from_le_bytes(SIG_CENTRAL)) {
                return Err(ZipError::NotZip("zip 中央目录记录损坏".to_string()));
            }
            let flags = read_u16(&data, cursor + 8).unwrap_or(0);
            let method = read_u16(&data, cursor + 10).unwrap_or(0);
            let crc32 = read_u32(&data, cursor + 16).unwrap_or(0);
            let compressed_size = read_u32(&data, cursor + 20).unwrap_or(0) as u64;
            let uncompressed_size = read_u32(&data, cursor + 24).unwrap_or(0) as u64;
            let name_len = read_u16(&data, cursor + 28).unwrap_or(0) as usize;
            let extra_len = read_u16(&data, cursor + 30).unwrap_or(0) as usize;
            let comment_len = read_u16(&data, cursor + 32).unwrap_or(0) as usize;
            let local_offset = read_u32(&data, cursor + 42).unwrap_or(0) as u64;
            if flags & 0x0001 != 0 {
                return Err(ZipError::Unsupported("不支持加密的 zip 条目".to_string()));
            }
            if method != METHOD_STORE && method != METHOD_DEFLATE {
                return Err(ZipError::Unsupported(format!("不支持的 zip 压缩方法：{method}")));
            }
            if compressed_size == 0xFFFF_FFFF || uncompressed_size == 0xFFFF_FFFF || local_offset == 0xFFFF_FFFF {
                return Err(ZipError::Unsupported("不支持 ZIP64 条目".to_string()));
            }
            let name_start = cursor + 46;
            let name_end = name_start.checked_add(name_len).ok_or_else(|| ZipError::NotZip("zip 条目名越界".to_string()))?;
            let name_bytes = data.get(name_start..name_end).ok_or_else(|| ZipError::NotZip("zip 条目名越界".to_string()))?;
            let name = String::from_utf8(name_bytes.to_vec())
                .map_err(|_| ZipError::Unsupported(format!("zip 条目名不是 UTF-8：{:?}", String::from_utf8_lossy(name_bytes))))?;
            if name.is_empty() || name.starts_with('/') || name.contains('\\') || name.split('/').any(|s| s == ".." || s.is_empty()) {
                return Err(ZipError::NotZip(format!("zip 含非法条目路径：{name:?}")));
            }
            if !seen.insert(name.clone()) {
                return Err(ZipError::NotZip(format!("zip 含重复条目：{name}")));
            }
            members.push(ZipMember { name, method, crc32, compressed_size, uncompressed_size, local_header_offset: local_offset });
            cursor = name_end + extra_len + comment_len;
        }
        if cursor != cd_offset + cd_size {
            return Err(ZipError::NotZip("zip 中央目录长度不一致".to_string()));
        }
        Ok(Self { data, members })
    }

    pub fn members(&self) -> &[ZipMember] {
        &self.members
    }

    pub fn contains(&self, name: &str) -> bool {
        self.members.iter().any(|m| m.name == name)
    }

    /// Decompress one member and verify its CRC-32 and declared size.
    pub fn read(&self, name: &str) -> Result<Vec<u8>, ZipError> {
        let member = self
            .members
            .iter()
            .find(|m| m.name == name)
            .ok_or_else(|| ZipError::NotZip(format!("zip 中缺少条目：{name}")))?;
        let offset = member.local_header_offset as usize;
        if read_u32(&self.data, offset) != Some(u32::from_le_bytes(SIG_LOCAL)) {
            return Err(ZipError::NotZip(format!("条目 {name} 的本地头损坏")));
        }
        let name_len = read_u16(&self.data, offset + 26).unwrap_or(0) as usize;
        let extra_len = read_u16(&self.data, offset + 28).unwrap_or(0) as usize;
        let data_start = offset
            .checked_add(30)
            .and_then(|v| v.checked_add(name_len))
            .and_then(|v| v.checked_add(extra_len))
            .ok_or_else(|| ZipError::NotZip(format!("条目 {name} 的数据偏移越界")))?;
        let data_end = data_start
            .checked_add(member.compressed_size as usize)
            .ok_or_else(|| ZipError::NotZip(format!("条目 {name} 的数据长度越界")))?;
        let compressed = self
            .data
            .get(data_start..data_end)
            .ok_or_else(|| ZipError::NotZip(format!("条目 {name} 的数据被截断")))?;
        let plain: Vec<u8> = if member.method == METHOD_STORE {
            if member.compressed_size != member.uncompressed_size {
                return Err(ZipError::Corrupted(format!("条目 {name} 存储大小不一致")));
            }
            compressed.to_vec()
        } else {
            use flate2::read::DeflateDecoder;
            let mut decoder = DeflateDecoder::new(compressed);
            let mut out = Vec::with_capacity(member.uncompressed_size.min(16 * 1024 * 1024) as usize);
            decoder
                .read_to_end(&mut out)
                .map_err(|e| ZipError::Corrupted(format!("条目 {name} 解压失败（数据损坏）：{e}")))?;
            out
        };
        if plain.len() as u64 != member.uncompressed_size {
            return Err(ZipError::Corrupted(format!(
                "条目 {name} 解压后大小不一致（清单 {} 字节，实际 {} 字节）",
                member.uncompressed_size,
                plain.len()
            )));
        }
        let actual_crc = crc32fast::hash(&plain);
        if actual_crc != member.crc32 {
            return Err(ZipError::Corrupted(format!(
                "条目 {name} CRC-32 校验失败（数据已损坏或被篡改）"
            )));
        }
        Ok(plain)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrips_stored_and_deflated_members() {
        let mut buf = Vec::new();
        {
            let mut writer = ZipWriter::new(&mut buf);
            writer.add_bytes("manifest.json", b"{\"hello\":\"world\"}", true).unwrap();
            writer
                .add_bytes("data/raw.bin", &[0u8, 1, 2, 3, 250, 251, 252], false)
                .unwrap();
            writer.finish().unwrap();
        }
        let archive = ZipArchive::open(buf).unwrap();
        assert_eq!(archive.members().len(), 2);
        assert_eq!(archive.read("manifest.json").unwrap(), b"{\"hello\":\"world\"}");
        assert_eq!(archive.read("data/raw.bin").unwrap(), vec![0u8, 1, 2, 3, 250, 251, 252]);
    }

    #[test]
    fn detects_flipped_bit_as_crc_error() {
        let mut buf = Vec::new();
        {
            let mut writer = ZipWriter::new(&mut buf);
            writer.add_bytes("data/note.txt", b"abcdefghij", false).unwrap();
            writer.finish().unwrap();
        }
        let name_bytes: &[u8] = b"data/note.txt";
        let name_pos = buf.windows(name_bytes.len()).position(|w| w == name_bytes).unwrap();
        let data_pos = name_pos + name_bytes.len();
        buf[data_pos] ^= 0xFF;
        let archive = ZipArchive::open(buf).unwrap();
        match archive.read("data/note.txt") {
            Err(ZipError::Corrupted(_)) => {}
            other => panic!("expected CRC corruption, got {other:?}"),
        }
    }

    #[test]
    fn rejects_garbage_and_truncation() {
        assert!(matches!(ZipArchive::open(b"not a zip at all".to_vec()), Err(ZipError::NotZip(_))));
        let mut buf = Vec::new();
        {
            let mut writer = ZipWriter::new(&mut buf);
            writer.add_bytes("manifest.json", b"{}", true).unwrap();
            writer.finish().unwrap();
        }
        let truncated = buf[..buf.len() - 8].to_vec();
        assert!(ZipArchive::open(truncated).is_err());
    }
}