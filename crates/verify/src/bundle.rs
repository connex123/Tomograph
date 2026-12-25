//! A deliberately synthetic demonstration profile. No network or VM calls.
use crate::{Source, Transcript, checked};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{Read, Write},
    path::Path,
};

type Result<T> = std::result::Result<T, String>;
const PROFILE: &str = "tomo.synthetic-repair.v1";
const TRANSCRIPT: &str = include_str!("../fixtures/synthetic.json");
const CANDIDATE: &str = include_str!("../../grader/fixtures/repair.json");
const FILES: [&str; 4] = [
    "continuity.json",
    "events.json",
    "trial.json",
    "verdict.json",
];

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    schema: String,
    run: String,
    branch: String,
    sha256: [String; 4],
}

fn hash(data: &str) -> String {
    format!("{:x}", Sha256::digest(data.as_bytes()))
}

fn events(t: &Transcript, trial: &str) -> Vec<Value> {
    let mut rows = Vec::new();
    let mut append = |op: String, subject: &str, evidence: String| {
        for kind in ["accepted", "dispatched", "observed", "completed"] {
            let seq = rows.len() + 1;
            rows.push(json!({
                "version":1,"run":t.marker,"sequence":seq,"request":op,"operation":op,
                "actor":"fixture","kind":kind,"subject":subject,"generation":1,
                "boot":"simulation","clock":"monotonic","elapsed_us":seq*100,
                "source":"synthetic","evidence":evidence
            }));
        }
    };
    append("capture".into(), &t.machines[0].id, t.point.clone());
    for m in &t.machines[1..] {
        append(format!("start-{}", m.role), &m.id, m.boot.clone());
    }
    append("evaluate".into(), &t.machines[2].id, hash(trial));
    rows
}

fn read(dir: &Path, name: &str) -> Result<String> {
    let path = dir.join(name);
    if !path.symlink_metadata().is_ok_and(|m| m.is_file()) {
        return Err(format!("missing or nonregular artifact {name}"));
    }
    let mut data = String::new();
    const MAX: u64 = 1024 * 1024;
    File::open(path)
        .and_then(|f| f.take(MAX + 1).read_to_string(&mut data))
        .map_err(|e| format!("{name}: {e}"))?;
    if data.len() as u64 > MAX {
        return Err(format!("oversized artifact {name}"));
    }
    Ok(data)
}
fn write(dir: &Path, name: &str, data: &str) -> Result<()> {
    File::create_new(dir.join(name))
        .and_then(|mut f| f.write_all(data.as_bytes()))
        .map_err(|e| format!("{name}: {e}"))
}

/// Only write into a newly-created directory. Write the manifest last.
pub fn demo(dir: &Path) -> Result<()> {
    let t = checked(TRANSCRIPT)?;
    let receipts =
        serde_json::to_string_pretty(&events(&t, CANDIDATE)).map_err(|e| e.to_string())?;
    let verdict = tomo_grader::grade(CANDIDATE)?;
    let data = [TRANSCRIPT, &receipts, CANDIDATE, &verdict];
    let manifest = Manifest {
        schema: PROFILE.into(),
        run: t.marker,
        branch: t.machines[2].id.clone(),
        sha256: data.map(hash),
    };
    fs::create_dir(dir).map_err(|e| format!("use a new output directory: {e}"))?;
    for (name, body) in FILES.into_iter().zip(data) {
        write(dir, name, body)?;
    }
    write(
        dir,
        "manifest.json",
        &serde_json::to_string_pretty(&manifest).map_err(|e| e.to_string())?,
    )?;
    verify(dir)
}

fn verify_witnesses(t: &Transcript) -> Result<()> {
    // The synthetic fixture uses a public test vector. Real challenges must stay private.
    let sum = t.n * (t.n + 1) / 2;
    for (i, digest) in t.expected.iter().enumerate() {
        let hex = &t.nonces[usize::from(i > 0)];
        let nonce: Vec<_> = (0..64)
            .step_by(2)
            .map(|j| u8::from_str_radix(&hex[j..j + 2], 16).expect("validated hexadecimal"))
            .collect();
        let actual = Sha256::new()
            .chain_update(b"tomograph/worker/v1")
            .chain_update(std::array::from_fn::<u8, 32, _>(|j| j as u8))
            .chain_update(nonce)
            .chain_update((sum + u64::from(i == 2)).to_be_bytes())
            .finalize();
        if format!("{actual:x}") != *digest {
            return Err("synthetic witness mismatch".into());
        }
    }
    Ok(())
}

/// Verify the fixed synthetic profile even when a checksum was recomputed.
pub fn verify(dir: &Path) -> Result<()> {
    let manifest: Manifest =
        serde_json::from_str(&read(dir, "manifest.json")?).map_err(|e| e.to_string())?;
    if manifest.schema != PROFILE {
        return Err("unsupported bundle profile".into());
    }
    let mut data = Vec::new();
    for (name, expected) in FILES.into_iter().zip(manifest.sha256) {
        let body = read(dir, name)?;
        if hash(&body) != expected {
            return Err(format!("checksum mismatch: {name}"));
        }
        data.push(body);
    }
    let t = checked(&data[0])?;
    if !matches!(t.source, Source::Synthetic)
        || t.marker != manifest.run
        || t.machines[2].id != manifest.branch
    {
        return Err("incorrect source, run or branch".into());
    }
    verify_witnesses(&t)?;
    let s = tomo_domain::check_events(&data[1])?;
    let rows: Vec<Value> = serde_json::from_str(&data[1]).map_err(|e| e.to_string())?;
    if s.completed != 6 || s.pending != 0 || s.failed != 0 || rows != events(&t, &data[2]) {
        return Err("operation evidence disagrees with lineage or trial".into());
    }
    let actual = tomo_grader::grade(&data[2])?;
    let parsed: Value = serde_json::from_str(&actual).map_err(|e| e.to_string())?;
    // The v1 profile is a fixed repair, not arbitrary caller-supplied code.
    // An unkeyed manifest and a consistent transcript alone cannot bind that
    // identity: all hashes and the claimed outputs can be replaced together.
    let repair = include_str!("../../grader/fixtures/repair.py");
    if parsed["candidate_sha256"] != hash(repair) {
        return Err("unexpected source for the synthetic repair profile".into());
    }
    if actual != data[3]
        || parsed["batch_size"] != t.n
        || parsed["functional"] != "pass"
        || parsed["reward"] != 1
    {
        return Err("repair verdict disagrees with the replayed oracle or batch".into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reject_rebound_trial_with_unrelated_source_even_after_rebuilding_every_reference() {
        let dir = std::env::temp_dir().join(format!("tomo-rebound-{}", std::process::id()));
        demo(&dir).unwrap();
        let mut trial: Value = serde_json::from_str(CANDIDATE).unwrap();
        let unrelated = "def total(entries):\n    return 0\n";
        trial["scan"]["candidate"]["source"] = json!(unrelated);
        trial["scan"]["candidate"]["sha256"] = json!(hash(unrelated));
        trial["trial"]["candidate_sha256"] = json!(hash(unrelated));
        // Preserve the real repair's passing outputs while replacing every local
        // reference to its bytes, including the event log and manifest.
        let trial = trial.to_string();
        let transcript = checked(TRANSCRIPT).unwrap();
        let log = serde_json::to_string(&events(&transcript, &trial)).unwrap();
        let verdict = tomo_grader::grade(&trial).unwrap();
        let mut manifest: Manifest =
            serde_json::from_str(&read(&dir, "manifest.json").unwrap()).unwrap();
        for (i, body) in [(1, log), (2, trial), (3, verdict)] {
            manifest.sha256[i] = hash(&body);
            fs::write(dir.join(FILES[i]), body).unwrap();
        }
        fs::write(
            dir.join("manifest.json"),
            serde_json::to_string(&manifest).unwrap(),
        )
        .unwrap();
        let outcome = verify(&dir);
        fs::remove_dir_all(dir).unwrap();
        assert!(
            outcome.is_err(),
            "accepted unrelated code as the synthetic repair"
        );
    }

    #[test]
    fn recheck_semantics_even_with_fresh_checksums() {
        let dir = std::env::temp_dir().join(format!("tomo-evidence-{}", std::process::id()));
        demo(&dir).unwrap();
        assert!(demo(&dir).is_err());
        let original = read(&dir, "manifest.json").unwrap();
        for (index, key, replacement) in [
            (0, "/source", json!("recorded")),
            (0, "/inventory/after", json!(["leaked"])),
            (1, "/3/kind", json!("failed")),
            (1, "/7/evidence", json!("disk-B")),
            (2, "/trial/completed", json!(false)),
            (3, "/reward", json!(0)),
        ] {
            let file = dir.join(FILES[index]);
            let before = read(&dir, FILES[index]).unwrap();
            let mut changed: Value = serde_json::from_str(&before).unwrap();
            *changed.pointer_mut(key).unwrap() = replacement;
            let after = changed.to_string();
            fs::write(&file, &after).unwrap();
            assert!(verify(&dir).unwrap_err().contains("checksum"));
            let mut new: Manifest = serde_json::from_str(&original).unwrap();
            new.sha256[index] = hash(&after);
            fs::write(
                dir.join("manifest.json"),
                serde_json::to_string(&new).unwrap(),
            )
            .unwrap();
            assert!(verify(&dir).is_err(), "accepted {key}");
            fs::write(&file, before).unwrap();
            fs::write(dir.join("manifest.json"), &original).unwrap();
        }
        verify(&dir).unwrap();
        fs::remove_file(dir.join("events.json")).unwrap();
        assert!(verify(&dir).is_err());
        fs::remove_dir_all(dir).unwrap();
    }
}
