//! Verify a closed, trusted local experiment without executing any candidate.
use super::{BUG, FIX, NAMES, PROFILE, Result, verify, visible_test};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    fs::{File, Metadata},
    io::{self, Read},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
};

fn open(path: &Path) -> Result<File> {
    let file = File::options()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() || meta.nlink() != 1 {
        return Err("expected a single regular evidence file".into());
    }
    Ok(file)
}

pub(super) fn image_hash(path: &Path) -> Result<String> {
    const SIZE: u64 = 32 * 1024 * 1024;
    let file = open(path)?;
    let mut hasher = Sha256::new();
    if file.metadata()?.len() != SIZE || io::copy(&mut file.take(SIZE + 1), &mut hasher)? != SIZE {
        return Err("expected a 32 MiB fixture image".into());
    }
    Ok(format!("{:x}", hasher.finalize()))
}

fn stamp(meta: Metadata) -> (u64, u64, u64, i64, i64) {
    (
        meta.dev(),
        meta.ino(),
        meta.len(),
        meta.ctime(),
        meta.ctime_nsec(),
    )
}

fn fields(value: &Value, keys: &[&str]) -> Result<()> {
    if value
        .as_object()
        .is_none_or(|m| m.len() != keys.len() || keys.iter().any(|k| !m.contains_key(*k)))
    {
        return Err("unexpected evidence fields".into());
    }
    Ok(())
}

/// Strict replay accepts the original writer's byte encoding only. This
/// detects duplicate keys even when both occurrences have identical values.
pub fn verify_evidence(dir: &Path) -> Result<String> {
    if !dir.symlink_metadata()?.is_dir() {
        return Err("expected an experiment directory".into());
    }
    let mut files = vec![
        "report.json".to_string(),
        "journal.sqlite".into(),
        "base.ext4".into(),
    ];
    for name in NAMES {
        files.extend([format!("{name}.json"), format!("{name}.ext4")]);
    }
    let snapshot = || -> Result<Vec<_>> {
        files
            .iter()
            .map(|name| Ok(stamp(open(&dir.join(name))?.metadata()?)))
            .collect()
    };
    let before = snapshot()?;
    let mut raw = String::new();
    const LIMIT: u64 = 512 * 1024;
    open(&dir.join("report.json"))?
        .take(LIMIT + 1)
        .read_to_string(&mut raw)?;
    if raw.len() as u64 > LIMIT {
        return Err("oversized experiment report".into());
    }
    let report: Value = serde_json::from_str(&raw)?;
    fields(
        &report,
        &[
            "reservations_mib_and_queue",
            "profile",
            "batch_size",
            "scheduler",
            "capacity_source",
            "execution",
            "jobs",
            "outbox",
        ],
    )?;
    if report["profile"] != PROFILE || raw != serde_json::to_string_pretty(&report)? {
        return Err("expected the original v2 experiment report".into());
    }
    let summary = verify(&raw)?;
    let n = report["batch_size"].as_u64().ok_or("missing batch")? as u32;
    let mut commands = Vec::new();
    for (index, name) in NAMES.into_iter().enumerate() {
        let job = &report["jobs"][index];
        fields(job, &["name", "images", "diff", "record", "verdict"])?;
        fields(&job["images"], &["baseline_sha256", "candidate_sha256"])?;
        let expected = serde_json::to_vec_pretty(&job["record"])?;
        let mut record = Vec::new();
        open(&dir.join(format!("{name}.json")))?
            .take(expected.len() as u64 + 1)
            .read_to_end(&mut record)?;
        if record != expected {
            return Err(format!("{name} grading record mismatch").into());
        }
        commands.push((
            name,
            Sha256::digest(format!("{PROFILE}/{name}/{n}")).into(),
            serde_json::to_vec(job)?,
        ));
    }
    tomo_journal::verify_local(
        &dir.join("journal.sqlite"),
        PROFILE,
        &Sha256::digest(PROFILE).into(),
        &commands,
    )?;

    let baseline = dir.join("base.ext4");
    let original_test = visible_test(n, false);
    for (index, name) in NAMES.into_iter().enumerate() {
        let job = &report["jobs"][index];
        let image = dir.join(format!("{name}.ext4"));
        let candidate = if name == "repair" { FIX } else { BUG };
        let diff: Value = serde_json::from_str(&tomo_inspector::verify_batch_images(
            &baseline,
            &image,
            BUG.as_bytes(),
            candidate.as_bytes(),
            original_test.as_bytes(),
            visible_test(n, name == "tamper").as_bytes(),
        )?)?;
        if diff != job["diff"] {
            return Err(format!("{name} scan mismatch").into());
        }
    }
    // Hash entire images too. The original and baseline have the same
    // selected files, but their raw images are distinct evidence.
    if image_hash(&baseline)? != report["jobs"][0]["images"]["baseline_sha256"] {
        return Err("baseline image mismatch".into());
    }
    for (index, name) in NAMES.into_iter().enumerate() {
        if image_hash(&dir.join(format!("{name}.ext4")))?
            != report["jobs"][index]["images"]["candidate_sha256"]
        {
            return Err(format!("{name} image mismatch").into());
        }
    }
    if before != snapshot()? {
        return Err("evidence changed during verification".into());
    }
    Ok(summary)
}
