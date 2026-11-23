//! IndexScanner core (GODOT.md 4.7, ROADMAP G1-5). Pure Rust, no Godot types: unit-tested with `cargo test`.
//!
//! - Full scan: walk the project, record path / size / mtime / SHA-256, a uid and a dependency summary.
//! - Incremental scan: same walk, but files whose size and mtime are unchanged reuse the cached entry
//!   (no re-hash); reports only changed and removed files. A stat walk is used instead of trusting
//!   editor file-system signals alone, because those can be merged or lost (GODOT.md 5).
//! - Dependency summary: `[ext_resource ... path=/uid=]` in .tscn/.tres, and "res://..." string literals in
//!   .gd / .gdshader / project.godot. Only text files up to PARSE_LIMIT are parsed; larger files are hashed only.
//! - Never indexed: hidden directories (.godot, .git, ...), directories with a .gdignore file (Godot leaves them out of
//!   the project too - e.g. the Python a GodotForge release carries, M8), import/uid metadata, symlinks / junctions,
//!   and files that look like credentials or private keys (DESIGN 11.2).

use std::collections::{BTreeSet, HashMap};
use std::fs::{self, File};
use std::io::{BufReader, Read};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Instant, UNIX_EPOCH};

use serde::Serialize;
use sha2::{Digest, Sha256};

pub const PARSE_LIMIT: u64 = 4 * 1024 * 1024;
pub const MAX_DEPS: usize = 64;

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct FileEntry {
    pub path: String,
    pub size: u64,
    pub mtime_ms: i64,
    pub sha256: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub uid: Option<String>,
    pub deps: Vec<String>,
}

#[derive(Debug, Default, Serialize)]
pub struct ScanStats {
    pub files: usize,
    pub bytes: u64,
    pub hashed: usize,
    pub reused: usize,
    pub skipped_sensitive: usize,
    pub skipped_invalid: usize,
    pub elapsed_ms: f64,
}

#[derive(Debug, Default)]
pub struct ScanOutcome {
    /// Full scan: every file. Incremental: added or changed files only.
    pub entries: Vec<FileEntry>,
    pub removed: Vec<String>,
    pub stats: ScanStats,
    pub cancelled: bool,
}

pub type Cache = HashMap<String, FileEntry>;

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Names that look like secrets: never indexed, not even their path.
pub fn is_sensitive(name: &str) -> bool {
    let n = name.to_ascii_lowercase();
    n == ".env"
        || n.starts_with(".env.")
        || n.starts_with("id_rsa")
        || n.starts_with("id_ed25519")
        || n.starts_with("id_ecdsa")
        || [".pem", ".key", ".p12", ".pfx", ".keystore", ".jks"].iter().any(|ext| n.ends_with(ext))
}

fn skip_file(name: &str) -> bool {
    let n = name.to_ascii_lowercase();
    n.ends_with(".import") || n.ends_with(".uid") || n.ends_with(".tmp") || n.ends_with('~')
}

/// res:// paths the protocol accepts (no backslash, no "..").
fn valid_res_path(rel: &str) -> bool {
    !rel.contains("..") && !rel.contains('\\') && rel.len() + 6 <= 512
}

fn mtime_ms(meta: &fs::Metadata) -> i64 {
    meta.modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

fn hash_file(path: &Path) -> std::io::Result<String> {
    let mut reader = BufReader::with_capacity(64 * 1024, File::open(path)?);
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 64 * 1024];
    loop {
        let n = reader.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex(&hasher.finalize()))
}

fn attr<'a>(line: &'a str, key: &str) -> Option<&'a str> {
    let pat = format!("{key}=\"");
    let start = line.find(&pat)? + pat.len();
    let end = line[start..].find('"')?;
    Some(&line[start..start + end])
}

/// Header uid and external resource references of a .tscn / .tres file.
pub fn parse_resource(text: &str) -> (Option<String>, Vec<String>) {
    let mut uid = None;
    let mut deps = BTreeSet::new();
    for (i, line) in text.lines().enumerate() {
        let line = line.trim_start();
        if i == 0 && (line.starts_with("[gd_scene") || line.starts_with("[gd_resource")) {
            uid = attr(line, "uid").map(str::to_string);
        } else if line.starts_with("[ext_resource") {
            if let Some(p) = attr(line, "path").filter(|p| p.starts_with("res://") && valid_res_path(&p[6..])) {
                deps.insert(p.to_string());
            } else if let Some(u) = attr(line, "uid").filter(|u| u.starts_with("uid://")) {
                deps.insert(u.to_string());
            }
        }
    }
    (uid, deps.into_iter().take(MAX_DEPS).collect())
}

/// "res://..." string literals (single or double quoted) - preload/load/extends targets, autoloads, main scene.
pub fn parse_literals(text: &str) -> Vec<String> {
    // project.godot autoloads are written "*res://...": the leading '*' marks a singleton.
    let mut deps = BTreeSet::new();
    let mut rest = text;
    while let Some(i) = rest.find("res://") {
        let before = &rest[..i];
        let quote = before.strip_suffix('*').unwrap_or(before).chars().last();
        let tail = &rest[i..];
        rest = &rest[i + 6..];
        let Some(q @ ('"' | '\'')) = quote else { continue };
        let Some(end) = tail.find(q) else { continue };
        let lit = &tail[..end];
        // an escaped quote inside a longer string (\"res://x.gd\") leaves a trailing backslash: not a path the
        // protocol accepts, so not a dependency (M5: found in a test script that writes a scene)
        if !lit.contains('\n') && lit.len() > 6 && valid_res_path(&lit[6..]) {
            deps.insert(lit.to_string());
        }
    }
    deps.into_iter().take(MAX_DEPS).collect()
}

fn describe(path: &Path, rel: &str, meta: &fs::Metadata) -> std::io::Result<FileEntry> {
    let sha256 = hash_file(path)?;
    let size = meta.len();
    let ext = rel.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
    let (mut uid, mut deps) = (None, Vec::new());
    if size <= PARSE_LIMIT {
        match ext.as_str() {
            "tscn" | "tres" => {
                (uid, deps) = parse_resource(&String::from_utf8_lossy(&fs::read(path)?));
            }
            "gd" | "gdshader" | "godot" => {
                deps = parse_literals(&String::from_utf8_lossy(&fs::read(path)?));
            }
            _ => {}
        }
    }
    if uid.is_none() {
        // scripts and other resources keep their uid in a sibling "<file>.uid"
        let mut side = path.as_os_str().to_owned();
        side.push(".uid");
        if let Ok(text) = fs::read_to_string(&side) {
            let t = text.trim();
            if t.starts_with("uid://") {
                uid = Some(t.to_string());
            }
        }
    }
    let self_path = format!("res://{rel}");
    deps.retain(|d| d != &self_path);
    Ok(FileEntry { path: self_path, size, mtime_ms: mtime_ms(meta), sha256, uid, deps })
}

fn walk(dir: &Path, root: &Path, out: &mut Vec<(String, std::path::PathBuf, fs::Metadata)>, stats: &mut ScanStats,
        cancel: &AtomicBool) {
    let Ok(entries) = fs::read_dir(dir) else { return };
    let mut entries: Vec<_> = entries.flatten().collect();
    entries.sort_by_key(|e| e.file_name());
    for entry in entries {
        if cancel.load(Ordering::Relaxed) {
            return;
        }
        let name = entry.file_name().to_string_lossy().to_string();
        let path = entry.path();
        // never follow links or junctions out of the project: DirEntry::metadata does not traverse symlinks, and on
        // Windows it comes with the directory listing itself (no extra call per file - M9 G9-2, about 5x faster)
        let Ok(meta) = entry.metadata() else { continue };
        if meta.file_type().is_symlink() || is_reparse_point(&meta) {
            continue;
        }
        if meta.is_dir() {
            // .gdignore: not part of the project for Godot, so not for the index either (M8: a release carries
            // ~7000 Python files in addons/godotforge/runtime, behind a .gdignore)
            if !name.starts_with('.') && !path.join(".gdignore").exists() {
                walk(&path, root, out, stats, cancel);
            }
            continue;
        }
        if skip_file(&name) {
            continue;
        }
        if is_sensitive(&name) {
            stats.skipped_sensitive += 1;
            continue;
        }
        let rel = path.strip_prefix(root).unwrap_or(&path).to_string_lossy().replace('\\', "/");
        if !valid_res_path(&rel) {
            stats.skipped_invalid += 1;
            continue;
        }
        out.push((rel, path, meta));
    }
}

#[cfg(windows)]
fn is_reparse_point(meta: &fs::Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
    meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
}

#[cfg(not(windows))]
fn is_reparse_point(_meta: &fs::Metadata) -> bool {
    false
}

/// Scan `root`, updating `cache`. `full`: report every file; otherwise only changes.
pub fn scan(root: &Path, cache: &mut Cache, full: bool, cancel: &AtomicBool) -> ScanOutcome {
    let t0 = Instant::now();
    let mut out = ScanOutcome::default();
    let mut found = Vec::new();
    walk(root, root, &mut found, &mut out.stats, cancel);
    if cancel.load(Ordering::Relaxed) {
        // the walk may have stopped early: its file list is incomplete, so nothing can be called removed
        out.cancelled = true;
        out.stats.elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
        return out;
    }
    let mut seen = std::collections::HashSet::with_capacity(found.len());
    for (rel, path, meta) in found {
        if cancel.load(Ordering::Relaxed) {
            out.cancelled = true;
            break;
        }
        let key = format!("res://{rel}");
        seen.insert(key.clone());
        out.stats.files += 1;
        out.stats.bytes += meta.len();
        let unchanged = cache.get(&key).is_some_and(|e| e.size == meta.len() && e.mtime_ms == mtime_ms(&meta));
        if unchanged {
            out.stats.reused += 1;
            if full {
                out.entries.push(cache[&key].clone());
            }
            continue;
        }
        match describe(&path, &rel, &meta) {
            Ok(entry) => {
                out.stats.hashed += 1;
                cache.insert(key, entry.clone());
                out.entries.push(entry);
            }
            Err(_) => {
                // unreadable right now (locked, deleted mid-scan): treat as absent this round
                seen.remove(&key);
                out.stats.files -= 1;
                out.stats.bytes -= meta.len();
            }
        }
    }
    if !out.cancelled {
        let mut removed: Vec<String> = cache.keys().filter(|k| !seen.contains(*k)).cloned().collect();
        removed.sort();
        for k in &removed {
            cache.remove(k);
        }
        out.removed = removed;
    }
    out.stats.elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
    out
}

/// Manifest revision: SHA-256 over sorted (path, sha256) pairs. The Runtime computes the same value.
pub fn revision(cache: &Cache) -> String {
    let mut keys: Vec<&String> = cache.keys().collect();
    keys.sort();
    let mut h = Sha256::new();
    for k in keys {
        h.update(k.as_bytes());
        h.update(b"\0");
        h.update(cache[k].sha256.as_bytes());
        h.update(b"\n");
    }
    format!("rev-{}", &hex(&h.finalize())[..16])
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread::sleep;
    use std::time::Duration;

    fn tmp(name: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("gf_scan_{name}_{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    fn write(root: &Path, rel: &str, text: &str) {
        let p = root.join(rel);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, text).unwrap();
    }

    fn project(name: &str) -> std::path::PathBuf {
        let root = tmp(name);
        write(&root, "project.godot", "[application]\nrun/main_scene=\"res://scenes/main.tscn\"\n[autoload]\nGame=\"*res://scripts/game.gd\"\n");
        write(&root, "scenes/main.tscn", "[gd_scene load_steps=3 format=3 uid=\"uid://main1\"]\n\n[ext_resource type=\"Script\" uid=\"uid://player1\" path=\"res://scripts/player.gd\" id=\"1\"]\n[ext_resource type=\"PackedScene\" uid=\"uid://enemy1\" id=\"2\"]\n\n[node name=\"Main\" type=\"Node2D\"]\n");
        write(&root, "scripts/player.gd", "extends CharacterBody2D\nconst Bullet = preload(\"res://scenes/bullet.tscn\")\nvar icon = load('res://icon.svg')\n");
        write(&root, "scripts/player.gd.uid", "uid://player1\n");
        write(&root, "scripts/game.gd", "extends Node\n");
        write(&root, "icon.svg", "<svg/>");
        write(&root, "icon.svg.import", "[remap]\n");
        write(&root, ".godot/imported/x.ctex", "binary");
        write(&root, ".env", "SECRET=1");
        write(&root, "keys/server.pem", "-----BEGIN-----");
        write(&root, "vendor/.gdignore", "");
        write(&root, "vendor/lib/huge.gd", "extends Node\n");   // a folder Godot ignores: never indexed
        root
    }

    #[test]
    fn full_scan_records_files_hashes_uids_and_deps() {
        let root = project("full");
        let mut cache = Cache::new();
        let out = scan(&root, &mut cache, true, &AtomicBool::new(false));
        let paths: Vec<&str> = out.entries.iter().map(|e| e.path.as_str()).collect();
        assert_eq!(paths, ["res://icon.svg", "res://project.godot", "res://scenes/main.tscn",
                           "res://scripts/game.gd", "res://scripts/player.gd"]);
        assert_eq!(out.stats.skipped_sensitive, 2, ".env and *.pem are never indexed");
        let main = out.entries.iter().find(|e| e.path.ends_with("main.tscn")).unwrap();
        assert_eq!(main.uid.as_deref(), Some("uid://main1"));
        assert_eq!(main.deps, ["res://scripts/player.gd", "uid://enemy1"]);
        let player = out.entries.iter().find(|e| e.path.ends_with("player.gd")).unwrap();
        assert_eq!(player.uid.as_deref(), Some("uid://player1"));
        assert_eq!(player.deps, ["res://icon.svg", "res://scenes/bullet.tscn"]);
        let proj = out.entries.iter().find(|e| e.path.ends_with("project.godot")).unwrap();
        assert_eq!(proj.deps, ["res://scenes/main.tscn", "res://scripts/game.gd"]);
        assert_eq!(player.sha256.len(), 64);
        assert_eq!(out.stats.hashed, 5);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn incremental_scan_reports_only_changes_and_reuses_hashes() {
        let root = project("incr");
        let mut cache = Cache::new();
        scan(&root, &mut cache, true, &AtomicBool::new(false));
        let rev1 = revision(&cache);
        let quiet = scan(&root, &mut cache, false, &AtomicBool::new(false));
        assert!(quiet.entries.is_empty() && quiet.removed.is_empty());
        assert_eq!((quiet.stats.hashed, quiet.stats.reused), (0, 5));
        assert_eq!(revision(&cache), rev1);

        sleep(Duration::from_millis(20));
        write(&root, "scripts/game.gd", "extends Node\nvar score := 0\n");
        write(&root, "scripts/enemy.gd", "extends Node2D\n");
        fs::remove_file(root.join("icon.svg")).unwrap();
        let out = scan(&root, &mut cache, false, &AtomicBool::new(false));
        let changed: Vec<&str> = out.entries.iter().map(|e| e.path.as_str()).collect();
        assert_eq!(changed, ["res://scripts/enemy.gd", "res://scripts/game.gd"]);
        assert_eq!(out.removed, ["res://icon.svg"]);
        assert_eq!(out.stats.hashed, 2);
        assert_ne!(revision(&cache), rev1);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn full_scan_after_cache_reports_everything_without_rehash() {
        let root = project("refull");
        let mut cache = Cache::new();
        scan(&root, &mut cache, true, &AtomicBool::new(false));
        let again = scan(&root, &mut cache, true, &AtomicBool::new(false));
        assert_eq!(again.entries.len(), 5);
        assert_eq!(again.stats.hashed, 0);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn cancel_stops_without_reporting_removals() {
        let root = project("cancel");
        let mut cache = Cache::new();
        scan(&root, &mut cache, true, &AtomicBool::new(false));
        let out = scan(&root, &mut cache, false, &AtomicBool::new(true));
        assert!(out.removed.is_empty(), "a cancelled walk must not delete the index");
        assert_eq!(cache.len(), 5);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn invalid_names_are_counted_not_indexed() {
        let root = tmp("invalid");
        write(&root, "a..b.gd", "x");
        write(&root, "ok.gd", "x");
        let out = scan(&root, &mut Cache::new(), true, &AtomicBool::new(false));
        assert_eq!(out.entries.len(), 1);
        assert_eq!(out.stats.skipped_invalid, 1);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn sensitive_names() {
        for n in [".env", ".env.local", "server.PEM", "id_rsa", "id_ed25519.pub", "release.keystore", "cert.pfx"] {
            assert!(is_sensitive(n), "{n}");
        }
        for n in ["player.gd", "environment.tres", "keyboard.png", "monkey.tscn"] {
            assert!(!is_sensitive(n), "{n}");
        }
    }

    #[test]
    fn literal_parser_edge_cases() {
        assert_eq!(parse_literals("a = \"res://x.gd\" + 'res://y.png'"), ["res://x.gd", "res://y.png"]);
        assert!(parse_literals("\"res://").is_empty(), "unterminated literal at end of file");
        assert!(parse_literals("\"res://\nfoo\"").is_empty(), "literal across lines ignored");
        // escaped quotes inside a string, and paths the protocol refuses, are not dependencies
        assert!(parse_literals(r#"const S := "path=\"res://m5/mover.gd\" id=\"1\"""#).is_empty(), "escaped quote");
        assert_eq!(parse_literals("load('res://../x.gd') + load(\"res://ok.gd\")"), ["res://ok.gd"]);
    }

    #[test]
    fn thousand_files_scan_quickly() {
        let root = tmp("perf");
        for i in 0..1000 {
            write(&root, &format!("res/dir{}/item{i}.tres", i % 20),
                  &format!("[gd_resource type=\"Resource\" format=3 uid=\"uid://r{i}\"]\n[ext_resource type=\"Script\" path=\"res://s.gd\" id=\"1\"]\n"));
        }
        let mut cache = Cache::new();
        let out = scan(&root, &mut cache, true, &AtomicBool::new(false));
        assert_eq!(out.entries.len(), 1000);
        let again = scan(&root, &mut cache, false, &AtomicBool::new(false));
        eprintln!("1000 files: full {:.1} ms, incremental {:.1} ms", out.stats.elapsed_ms, again.stats.elapsed_ms);
        assert!(out.stats.elapsed_ms < 30_000.0);
        let _ = fs::remove_dir_all(root);
    }
}
