//! Controlled fixture. A matching commitment is not guest attestation.
use serde_json::{Value, json};
use std::collections::BTreeMap;
pub const WORKER: &str = r#"
batch=10
umask 077
ulimit -c 0
if [ -r /proc/swaps ]; then
    { read -r header; if read -r active; then exit 65; fi; } < /proc/swaps
fi
random_value() {
    dd if=/dev/urandom bs=32 count=1 2>/dev/null | base64
}
challenge=$(random_value)
[ "${#challenge}" = 44 ] || exit 66
mkdir -p /tomo-witness
cd /tomo-witness
total=0
if [ ! -f origin ]; then
    public=$(random_value)
    [ "${#public}" = 44 ] || exit 67
    printf '%s\n' "$public" | sha256sum | cut -c1-64 > origin
    printf '%s\n' "$batch" > size
    printf '%s\n' base > marker
    sync
    i=1
    while [ "$i" -le "$batch" ]; do
        total=$((total + i))
        i=$((i + 1))
    done
fi
mkdir -p /dev/tomo-fifo
mkfifo /dev/tomo-fifo/out
mkfifo /dev/tomo-fifo/in
while :; do
    IFS= read -r op < /dev/tomo-fifo/in
    IFS= read -r origin < origin
    IFS= read -r size < size
    IFS= read -r branch < marker
    [ "$size" = "$batch" ] || exit 68
    if [ "$op" != read ]; then
        [ "$branch" = base ] || exit 69
        case "$op" in
            parent) total=$((total + 2)) ;;
            A|B)
                # Only B checks whether ID 1 was already included.
                retry_id=1
                if [ "$op" = A ] || [ "$retry_id" -gt "$batch" ]; then
                    total=$((total + retry_id))
                fi ;;
            D) total=$((total + 3)) ;;
            *) exit 70 ;;
        esac
        printf '%s\n' "$op" > marker
        sync
        IFS= read -r branch < marker
    fi
    proof=$(printf 'tomo-batch-v1:%s' "$challenge" | sha256sum | cut -c1-64)
    printf '%s %s %s %s %s\n' "$origin" "$size" "$proof" "$branch" "$total" > /dev/tomo-fifo/out
done
"#;
pub fn request(command: &str) -> String {
    if !matches!(command, "read" | "parent" | "A" | "B" | "D") {
        return "exit 64".into();
    }
    format!(
        r#"
i=0
while [ ! -p /dev/tomo-fifo/in ]; do
    i=$((i+1))
    [ "$i" -lt 10 ] || exit 71
    sleep 1
done
printf '%s\n' '{command}' > /dev/tomo-fifo/in
IFS= read -r reply < /dev/tomo-fifo/out
printf '%s\n' "$reply"
"#
    )
}
struct Sample<'a> {
    origin: &'a str,
    batch: u64,
    proof: &'a str,
    branch: &'a str,
    total: u64,
}
fn parse(line: &str) -> Option<Sample<'_>> {
    if line.len() > 192 {
        return None;
    }
    let mut fields = line.strip_suffix('\n').unwrap_or(line).split(' ');
    let hex = |s: &str| {
        s.len() == 64
            && s.bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    };
    let number = |s: &str| s.parse::<u64>().ok().filter(|n| n.to_string() == s);
    let s = Sample {
        origin: fields.next()?,
        batch: number(fields.next()?)?,
        proof: fields.next()?,
        branch: fields.next()?,
        total: number(fields.next()?)?,
    };
    (fields.next().is_none()
        && (2..=10000).contains(&s.batch)
        && hex(s.origin)
        && hex(s.proof)
        && s.origin != s.proof)
        .then_some(s)
}
pub fn verify(samples: &BTreeMap<String, String>) -> Result<Value, String> {
    let get = |key: &str| {
        samples
            .get(key)
            .and_then(|s| parse(s))
            .ok_or_else(|| format!("missing or malformed witness at {key}"))
    };
    let parent = get("parent_before")?;
    let n = parent.batch;
    let expected = n * (n + 1) / 2;
    let required = [
        ("parent_before", "base", expected),
        ("parent_after", "parent", expected + 2),
        ("A_before", "base", expected),
        ("A_after", "A", expected + 1),
        ("B_before", "base", expected),
        ("B_after", "B", expected),
        ("cold", "base", 0),
        ("D_before", "base", expected),
        ("D_after", "D", expected + 3),
        ("parent_final", "parent", expected + 2),
        ("A_final", "A", expected + 1),
        ("B_final", "B", expected),
    ];
    if samples.len() != required.len() {
        return Err("wrong witness count".into());
    }
    for (key, branch, total) in required {
        let s = get(key)?;
        if s.origin != parent.origin || s.batch != n {
            return Err(format!("disk provenance mismatch at {key}"));
        }
        if (s.proof == parent.proof) == (key == "cold") {
            return Err(format!("volatile continuity mismatch at {key}"));
        }
        if (s.branch, s.total) != (branch, total) {
            return Err(format!("branch state mismatch at {key}"));
        }
    }
    let grade = |key: &str| -> Result<Value, String> {
        let observed = get(key)?.total;
        Ok(json!({"observed":observed,"reward":u8::from(observed==expected)}))
    };
    Ok(json!({
        "batch_size":n,"expected_sum":expected,
        "shared_origin":true,"volatile_continuity":true,"cold_distinct":true,
        "branch_isolation":true,"late_restore":true,
        "grades":{"A":grade("A_after")?,"B":grade("B_after")?}
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> BTreeMap<String, String> {
        [
            ("parent_before", "base", 153),
            ("parent_after", "parent", 155),
            ("A_before", "base", 153),
            ("A_after", "A", 154),
            ("B_before", "base", 153),
            ("B_after", "B", 153),
            ("cold", "base", 0),
            ("D_before", "base", 153),
            ("D_after", "D", 156),
            ("parent_final", "parent", 155),
            ("A_final", "A", 154),
            ("B_final", "B", 153),
        ]
        .into_iter()
        .map(|(key, marker, total)| {
            let proof = if key == "cold" { "c" } else { "b" };
            (
                key.to_owned(),
                format!(
                    "{} 17 {} {marker} {total}\n",
                    "a".repeat(64),
                    proof.repeat(64)
                ),
            )
        })
        .collect()
    }
    #[test]
    fn rejects_each_missing_or_corrupted_observation() {
        let matrix = fixture();
        let v = verify(&matrix).unwrap();
        assert_eq!(v["grades"]["A"]["reward"], 0);
        assert_eq!(v["grades"]["B"]["reward"], 1);
        assert!(!v.to_string().contains(&"a".repeat(64)));
        for key in matrix.keys() {
            let mut changed = matrix.clone();
            let original = changed.remove(key).unwrap();
            assert!(verify(&changed).is_err());
            for field in 0..5 {
                let mut tokens: Vec<_> = original.split_whitespace().collect();
                let replacement = "e".repeat(64);
                tokens[field] = match field {
                    0 => &replacement,
                    1 => "18",
                    2 if key == "cold" => continue,
                    2 => &replacement,
                    3 => "alien",
                    _ => "999",
                };
                changed.insert(key.clone(), tokens.join(" "));
                assert!(verify(&changed).is_err(), "{key} {field}");
            }
        }
    }
    #[test]
    fn rejects_replay_and_unsafe_input() {
        let mut matrix = fixture();
        matrix.insert(
            "cold".into(),
            matrix["cold"].replace(&"c".repeat(64), &"b".repeat(64)),
        );
        assert!(verify(&matrix).is_err());
        assert_eq!(request("read; exit"), "exit 64");
        assert!(parse(&"0".repeat(193)).is_none());
        assert!(parse(&fixture()["A_before"].replace(" 17 ", " 017 ")).is_none());
    }
}
