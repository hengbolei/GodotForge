//! GodotForge EditorHost.
//!
//! - `GfIndexScanner` (M1, G1-5): background project scan, see scan.rs.
//! - `GfEditorHost`: M0 prototype that proved three things for the GDExtension ADR:
//! 1. the gdext toolchain builds a DLL that loads in the pinned Godot 4.7.2 editor;
//! 2. Rust code can call editor APIs (EditorInterface);
//! 3. performance-sensitive work (IndexScanner-style hashing) runs natively.

mod scan;

use std::collections::VecDeque;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Instant;

use godot::classes::{EditorInterface, GDScript, ProjectSettings};
use godot::init::InitStage;
use godot::prelude::*;
use sha2::{Digest, Sha256};

struct EditorHostExtension;

#[gdextension]
unsafe impl ExtensionLibrary for EditorHostExtension {
    fn on_stage_init(stage: InitStage) {
        if stage == InitStage::MainLoop && godot::init::is_editor_hint() {
            Callable::from_fn("gf_settle_editor_docs", |_| settle_editor_docs()).call_deferred(&[]);
        }
    }
}

/// Works around a Godot 4.7.2 exit crash (M6 step 7, see docs/m6/README.md section 5.7).
///
/// When this library is loaded mid-session (first editor open of a project, no `.godot` yet),
/// the editor regenerates its help docs on a worker thread, which `call_deferred`s
/// `EditorHelp::_gen_extensions_docs`. If the editor quits before that deferred call runs (e.g.
/// `--import`), `~EditorNode` frees the doc data first and the last `MessageQueue::flush()` runs
/// `DocTools::generate` on a null pointer as soon as any extension class exists (ours do).
/// `ScriptEditor.clear_docs_from_script` goes through `EditorHelp::get_doc_data()`, which joins
/// that worker; done one frame after load, the deferred doc generation then runs while the editor
/// is alive. The throwaway script's doc is named `""`, so nothing is removed.
fn settle_editor_docs() {
    if !godot::init::is_singleton_available::<EditorInterface>() {
        return;
    }
    let Some(mut script_editor) = EditorInterface::singleton().get_script_editor() else { return };
    let mut script = GDScript::new_gd();
    script.set_source_code("extends RefCounted\n");
    if script.reload() == godot::global::Error::OK {
        script_editor.clear_docs_from_script(&script);
    }
}

#[derive(GodotClass)]
#[class(tool, init, base = RefCounted)]
struct GfEditorHost {
    base: Base<RefCounted>,
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn walk(dir: &Path, out: &mut Vec<(String, String)>, root: &Path) {
    let Ok(entries) = fs::read_dir(dir) else { return };
    for entry in entries.flatten() {
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        if name == ".godot" || name == ".git" {
            continue;
        }
        if path.is_dir() {
            walk(&path, out, root);
        } else if let Ok(bytes) = fs::read(&path) {
            let rel = path.strip_prefix(root).unwrap_or(&path).to_string_lossy().replace('\\', "/");
            out.push((rel, hex(&Sha256::digest(&bytes))));
        }
    }
}

#[godot_api]
impl GfEditorHost {
    /// Crate version, to confirm which build is loaded.
    #[func]
    fn version() -> GString {
        GString::from(env!("CARGO_PKG_VERSION"))
    }

    /// Path of the scene currently open in the editor ("" if none). Exercises EditorInterface from Rust.
    #[func]
    fn edited_scene_path() -> GString {
        EditorInterface::singleton()
            .get_edited_scene_root()
            .map(|n| n.get_scene_file_path())
            .unwrap_or_default()
    }

    /// Hash every file under a res:// directory (skipping .godot/.git).
    /// Returns JSON: {"files": n, "elapsed_ms": t, "manifest_sha256": "..."}.
    #[func]
    fn hash_tree(res_dir: GString) -> GString {
        let abs = ProjectSettings::singleton().globalize_path(&res_dir).to_string();
        let root = Path::new(&abs);
        let t0 = Instant::now();
        let mut entries = Vec::new();
        walk(root, &mut entries, root);
        entries.sort();
        let mut manifest = Sha256::new();
        for (rel, h) in &entries {
            manifest.update(rel.as_bytes());
            manifest.update(b"\0");
            manifest.update(h.as_bytes());
            manifest.update(b"\n");
        }
        let json = format!(
            "{{\"files\":{},\"elapsed_ms\":{:.3},\"manifest_sha256\":\"{}\"}}",
            entries.len(),
            t0.elapsed().as_secs_f64() * 1000.0,
            hex(&manifest.finalize())
        );
        GString::from(json.as_str())
    }
}

// ---- IndexScanner ------------------------------------------------------------------------

/// Files per index.update notification (keeps each message far below the 4 MB limit).
const BATCH: usize = 200;

#[derive(Default)]
struct Shared {
    cache: scan::Cache,
    batches: VecDeque<String>,
    running: bool,
    scans: u64,
    revision: String,
    last_stats: String,
}

/// Background project scanner. The editor thread calls `start()`, then `poll_batch()` every frame;
/// each non-empty result is the params JSON of one `index.update` notification.
#[derive(GodotClass)]
#[class(tool, init, base = RefCounted)]
struct GfIndexScanner {
    base: Base<RefCounted>,
    shared: Arc<Mutex<Shared>>,
    cancel: Arc<AtomicBool>,
    worker: Option<JoinHandle<()>>,
}

fn batches_for(scan_id: &str, full: bool, out: scan::ScanOutcome, revision: &str) -> Vec<String> {
    let kind = if full { "full" } else { "incremental" };
    let chunks: Vec<&[scan::FileEntry]> = if out.entries.is_empty() { vec![&[]] } else { out.entries.chunks(BATCH).collect() };
    let last = chunks.len() - 1;
    chunks
        .into_iter()
        .enumerate()
        .map(|(i, files)| {
            let mut msg = serde_json::json!({
                "scan_id": scan_id, "kind": kind, "batch": i + 1, "final": i == last, "files": files,
            });
            if i == last {
                msg["removed"] = serde_json::json!(out.removed);
                msg["revision"] = serde_json::json!(revision);
                msg["stats"] = serde_json::json!(out.stats);
            }
            msg.to_string()
        })
        .collect()
}

#[godot_api]
impl GfIndexScanner {
    /// Start a scan of `res_root` on a worker thread. `full`: report every file (first scan after
    /// connecting); otherwise only changes since the previous scan. Returns false if one is running.
    #[func]
    fn start(&mut self, res_root: GString, full: bool) -> bool {
        let scan_id = {
            let mut s = self.shared.lock().unwrap();
            if s.running {
                return false;
            }
            s.running = true;
            s.scans += 1;
            format!("scan-{}", s.scans)
        };
        if let Some(h) = self.worker.take() {
            let _ = h.join(); // the previous scan already finished (running was false)
        }
        let root = PathBuf::from(ProjectSettings::singleton().globalize_path(&res_root).to_string());
        let shared = Arc::clone(&self.shared);
        let cancel = Arc::clone(&self.cancel);
        cancel.store(false, Ordering::Relaxed);
        self.worker = Some(std::thread::spawn(move || {
            let mut cache = std::mem::take(&mut shared.lock().unwrap().cache);
            let out = scan::scan(&root, &mut cache, full, &cancel);
            let revision = scan::revision(&cache);
            let mut s = shared.lock().unwrap();
            if !out.cancelled {
                s.last_stats = serde_json::to_string(&out.stats).unwrap_or_default();
                s.revision = revision.clone();
                let batches = batches_for(&scan_id, full, out, &revision);
                s.batches.extend(batches);
            }
            s.cache = cache;
            s.running = false;
        }));
        true
    }

    #[func]
    fn is_running(&self) -> bool {
        self.shared.lock().unwrap().running
    }

    /// Next index.update params as JSON, or "" when nothing is pending.
    #[func]
    fn poll_batch(&mut self) -> GString {
        self.shared.lock().unwrap().batches.pop_front().map(|b| GString::from(b.as_str())).unwrap_or_default()
    }

    #[func]
    fn revision(&self) -> GString {
        GString::from(self.shared.lock().unwrap().revision.as_str())
    }

    #[func]
    fn file_count(&self) -> i64 {
        self.shared.lock().unwrap().cache.len() as i64
    }

    /// Stats of the last completed scan as JSON.
    #[func]
    fn last_stats(&self) -> GString {
        GString::from(self.shared.lock().unwrap().last_stats.as_str())
    }

    /// Ask a running scan to stop; its results are discarded.
    #[func]
    fn cancel(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
    }
}

impl Drop for GfIndexScanner {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
        if let Some(h) = self.worker.take() {
            let _ = h.join();
        }
    }
}
