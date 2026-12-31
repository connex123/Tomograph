//! One-shot lifecycle driver for an exclusive, empty, pinned private lab.
use serde_json::{Value, json};
use std::{
    env,
    fs::{File, OpenOptions},
    future::IntoFuture,
    io::{Read, Seek, Write},
    net::Ipv4Addr,
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    time::{Duration, Instant},
};
use tokio::time::timeout;
use virtax::{Api, ApiKey, Arrival, Block, Bytes, Client, DiskState, Phase, PointState, Size};

pub use tomo_inventory::BUILD;
use tomo_inventory::placement::settled;
// BusyBox 1.37, Linux amd64 OCI manifest. Verify with scripts/verify_image.py.
pub const IMAGE: &str = "docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a";
pub const GRADE_IMAGE: &str = "docker.io/library/python@sha256:139b4d7d7a59d354cc889099e972f4b3e1652b71ee03209024e74c76660d8ac7";
type R<T> = Result<T, String>;

pub(super) const TEMPLATE: &str = "gradetemplate";
pub(super) const COPY_ORDER: [(&str, &str, u8); 4] = [
    ("gradeleft1", "left", 1),
    ("graderight1", "right", 1),
    ("graderight2", "right", 2),
    ("gradeleft2", "left", 2),
];

fn image(role: &str) -> &'static str {
    match role {
        "repo" | "repoleft" | "reporight" | "gradeleft" | "graderight" | TEMPLATE => GRADE_IMAGE,
        _ => IMAGE,
    }
}

// The journal identifies the upstream content. Only the transport authority
// changes in a dedicated offline build. Never fall back to the public registry.
fn import_reference(role: &str) -> String {
    let pin = image(role);
    if cfg!(feature = "local-registry") {
        let path = pin
            .strip_prefix("docker.io/")
            .expect("fixed Docker Hub pin");
        format!("127.0.0.1:5199/{path}")
    } else {
        pin.to_owned()
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Inspector {
    First,
    Second,
}

impl Inspector {
    fn roles(self) -> [&'static str; 3] {
        match self {
            Self::First => ["inspector", "left", "right"],
            Self::Second => ["inspector2", "left2", "right2"],
        }
    }

    fn accepts_sizes(self, previous: Option<[u64; 2]>, current: [u64; 2]) -> bool {
        match self {
            Self::First => previous.is_none(),
            Self::Second => previous == Some(current),
        }
    }
}

// Paired restores complete in either order. Record the boot disk with the
// provider's machine receipt, never infer it from parallel vector positions.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct OwnedMachine {
    id: String,
    boot: String,
    attachments: Option<(Inspector, [String; 2])>,
    seeded_role: Option<&'static str>,
}

enum StopPolicy {
    #[cfg(feature = "fault-drills")]
    Disconnect,
    #[cfg(feature = "fault-drills")]
    DisconnectStop,
    #[cfg(feature = "fault-drills")]
    DisconnectStoppedRemoval,
    Normal,
    RequireRunning,
    AlreadyStopped,
    Drill(usize),
}

impl OwnedMachine {
    fn new(id: &str, boot: &str) -> Self {
        Self {
            id: id.into(),
            boot: boot.into(),
            seeded_role: None,
            attachments: None,
        }
    }

    fn matches(&self, id: &str, boot: Option<&str>) -> bool {
        self.id == id && boot == Some(self.boot.as_str())
    }

    pub(super) fn first_inspector(id: &str, [boot, left, right]: [&str; 3]) -> Self {
        Self {
            id: id.into(),
            boot: boot.into(),
            seeded_role: None,
            attachments: Some((Inspector::First, [left.into(), right.into()])),
        }
    }

    pub(super) fn confirms(&self, m: &virtax::Machine, token: &str) -> bool {
        if let Some(role) = self.seeded_role
            && !super::grade_inspect::matches_grader(m, token, role, &self.boot)
        {
            return false;
        }
        if let Some((round, _)) = &self.attachments {
            let role = round.roles()[0];
            if m.shape.kind != virtax::Kind::Oci
                || m.shape.cpus != 1
                || m.shape.memory != Bytes::mib(512)
                || m.from.is_some()
                || m.name != format!("tomo-{role}")
                || m.labels.get("tomo-run").map(String::as_str) != Some(token)
                || m.labels.get("tomo").map(String::as_str) != Some(role)
            {
                return false;
            }
        }
        self.confirms_blocks(m.id.as_str(), m.shape.devices.len(), m.shape.blocks())
    }

    fn seeded_phase(&self, phase: Phase, wanted: Phase, assigned: bool, expected: Phase) -> bool {
        self.seeded_role.is_none()
            || (phase == expected && wanted == expected && assigned == (expected == Phase::Running))
    }

    fn confirms_blocks<'a>(
        &self,
        id: &str,
        devices: usize,
        blocks: impl Iterator<Item = &'a Block>,
    ) -> bool {
        let mut expected = vec![("boot", self.boot.as_str())];
        if let Some((_, [left, right])) = &self.attachments {
            if left == right || left == &self.boot || right == &self.boot {
                return false;
            }
            expected.extend([("left", left.as_str()), ("right", right.as_str())]);
        }
        if id != self.id || devices != expected.len() {
            return false;
        }
        for b in blocks {
            if !b.is_boot() && b.mount_at.is_some() {
                return false;
            }
            let Some(index) = expected
                .iter()
                .position(|&(name, disk)| name == b.name && disk == b.disk.as_str())
            else {
                return false;
            };
            expected.swap_remove(index);
        }
        expected.is_empty()
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
enum Removal {
    Machine(OwnedMachine),
    Disk(String),
    Point(String),
}

// A capture receipt settles the dispatch before readiness is known. Keep
// the source and all dependencies until its frozen boot is verified.
fn cleanup_points(
    earlier: &[(String, String)],
    point: Option<&str>,
    frozen: Option<&str>,
) -> R<Vec<String>> {
    let mut points: Vec<_> = earlier.iter().map(|(id, _)| id.clone()).collect();
    match (point, frozen) {
        (Some(id), Some(_)) => points.push(id.to_owned()),
        (None, None) => {}
        _ => return Err("unverified capture; retaining lab for reconciliation".into()),
    }
    Ok(points)
}

// A failed or interrupted barrier must leave all later dependencies intact.
// The private journal remains the recovery authority for the partial run.
async fn ordered_cleanup(
    machines: Vec<OwnedMachine>,
    disks: Vec<String>,
    points: Vec<String>,
    mut remove: impl AsyncFnMut(Removal) -> R<()>,
) -> R<()> {
    for machine in machines.into_iter().rev() {
        remove(Removal::Machine(machine)).await?;
    }
    for disk in disks.into_iter().rev() {
        remove(Removal::Disk(disk)).await?;
    }
    for id in points.into_iter().rev() {
        remove(Removal::Point(id)).await?;
    }
    Ok(())
}

fn was_removed(trace: &[Value], id: &str) -> bool {
    trace.iter().any(|r| {
        r["stage"] == "receipt"
            && match r["action"].as_str() {
                Some("remove_machine") => r["details"]["machine"] == id,
                Some("remove_disk") => r["details"]["id"] == id,
                _ => false,
            }
    })
}

// 12 setup rows, then 12 launches and 3 checked results per pair.
// Each intermediate retirement adds 12 stop/removal rows.
fn prefix_pair_ready(
    trace: &[Value],
    machines: &[OwnedMachine],
    disks: &[String],
    point: &str,
    frozen: &str,
    a: &str,
    b: &str,
) -> bool {
    let ([parent, first, second], [boot, left, right]) = (machines, disks) else {
        return false;
    };
    let Some(strategy) = trace
        .get(1)
        .and_then(|row| row["details"]["strategy"].as_str())
    else {
        return false;
    };
    let Some(rounds) = super::prefix::repeated_rounds(strategy) else {
        return false;
    };
    // The last pair belongs to ordinary cleanup, never intermediate retirement.
    if !(1..rounds).any(|round| trace.len() == round * 27)
        || parent.boot != *boot
        || trace[1]["action"] != "prefix_start"
        || trace[1]["details"] != json!({"strategy":strategy,"rows":100000})
        || trace[8]["details"]["machine"] != parent.id
        || trace[8]["details"]["action"] != "prepare"
        || trace[11]["action"] != "point_ready"
        || trace[11]["details"]["point"] != point
        || trace[11]["details"]["frozen_boot"] != frozen
    {
        return false;
    }
    let ids = [
        parent.id.as_str(),
        boot.as_str(),
        point,
        frozen,
        a,
        b,
        left.as_str(),
        right.as_str(),
    ];
    if ids
        .iter()
        .enumerate()
        .any(|(i, id)| id.is_empty() || ids[..i].contains(id) || was_removed(trace, id))
    {
        return false;
    }
    let pair = &trace[trace.len() - 15..];
    for (index, m) in [first, second].into_iter().enumerate() {
        let receipt = &pair[8 + index];
        if receipt["stage"] != "receipt"
            || receipt["action"] != "restore"
            || receipt["details"]["machine"] != m.id
            || receipt["details"]["disk"] != m.boot
        {
            return false;
        }
    }
    for (i, (role, id, disk)) in [("a", a, left), ("b", b, right)].into_iter().enumerate() {
        let copy = &pair[3 * i];
        let restore = &pair[6 + i];
        if !machines[1..].iter().any(|m| m.matches(id, Some(disk)))
            || copy["action"] != "copy_disk"
            || copy["details"]["role"] != role
            || copy["details"]["source"] != frozen
            || pair[3 * i + 1]["details"]["disk"] != *disk
            || restore["action"] != "restore"
            || restore["details"]["point"] != point
            || restore["details"]["role"] != role
            || restore["details"]["disk"] != *disk
        {
            return false;
        }
    }
    [
        ("a", a, "A"),
        ("b", b, "B"),
        ("repo", parent.id.as_str(), "check"),
    ]
    .into_iter()
    .zip(&pair[12..])
    .all(|((role, id, action), row)| {
        row["stage"] == "observed"
            && row["action"] == "prefix_trial"
            && row["details"]["machine"] == id
            && row["details"]["role"] == role
            && row["details"]["action"] == action
    }) && pair[14]["details"]["sha256"] == trace[8]["details"]["sha256"]
}

fn checked_size(size: Bytes) -> R<u64> {
    u64::try_from(size.whole())
        .ok()
        .filter(|n| *n > 0)
        .ok_or_else(|| "invalid inspector disk size".into())
}

pub(super) const PROOF_ROLES: [&str; 5] = ["parent", "a", "b", "cold", "d"];

fn ready_branch(row: &Value, role: &str, id: &str) -> bool {
    row["stage"] == "observed"
        && row["action"] == "branch_ready"
        && row["details"]["role"] == role
        && row["details"]["machine"] == id
}

// Require the serial proof schedule. The first Point is the restore source,
// never an Inspector input. Additional Points must belong to A and B in order.
fn proof_lineage(
    machines: &[OwnedMachine],
    disks: &[String],
    trace: &[Value],
    points: &[(&str, &str)],
) -> bool {
    if machines.len() < 5 || disks.len() < 5 || !(1..=3).contains(&points.len()) {
        return false;
    }
    let mut running = trace.iter().filter(|e| e["action"] == "running");
    for (i, role) in PROOF_ROLES.iter().enumerate() {
        let m = &machines[i];
        if m.attachments.is_some()
            || m.boot != disks[i]
            || disks[..i].contains(&m.boot)
            || machines[..i].iter().any(|prior| prior.id == m.id)
            || !running.next().is_some_and(|e| {
                e["stage"] == "observed"
                    && e["details"]["role"] == *role
                    && e["details"]["disk"] == m.boot
                    && e["details"]["machine"] == m.id
                    && e["details"]["nics"] == 0
            })
        {
            return false;
        }
    }
    if trace.iter().any(|e| e["action"] == "reset_a")
        || !trace.iter().any(|e| {
            e["action"] == "cold_final"
                && e["stage"] == "observed"
                && e["details"]["machine"] == machines[3].id
        })
    {
        return false;
    }
    let mut captures = trace
        .iter()
        .enumerate()
        .filter(|(_, e)| e["action"] == "point_ready");
    for (i, &(point, frozen)) in points.iter().enumerate() {
        let Some((n, ready)) = captures.next() else {
            return false;
        };
        if n < 2
            || ready["stage"] != "observed"
            || ready["details"]["point"] != point
            || ready["details"]["frozen_boot"] != frozen
        {
            return false;
        }
        let parent = &machines[i].id;
        let intent = &trace[n - 2];
        let receipt = &trace[n - 1];
        if intent["stage"] != "intent"
            || receipt["stage"] != "receipt"
            || intent["action"] != "capture"
            || receipt["action"] != "capture"
            || intent["details"]["parent"] != *parent
            || receipt["details"]["parent"] != *parent
            || receipt["details"]["point"] != point
            || i > 0 && (n < 3 || !ready_branch(&trace[n - 3], PROOF_ROLES[i], parent))
        {
            return false;
        }
    }
    captures.next().is_none()
}

fn inspector_ready(
    round: Inspector,
    machines: &[OwnedMachine],
    disks: &[String],
    last: Option<&Value>,
) -> bool {
    match (round, machines, disks) {
        (Inspector::First, [parent], [boot]) => {
            parent.boot == *boot && parent.attachments.is_none()
        }
        (Inspector::Second, [parent, prior], [parent_disk, boot, left, right]) => {
            parent.boot == *parent_disk
                && parent.attachments.is_none()
                && prior.id != parent.id
                && prior.boot == *boot
                && matches!(&prior.attachments,Some((Inspector::First,[l,r])) if l==left && r==right)
                && last.is_some_and(|e| {
                    e["stage"] == "observed"
                        && e["action"] == "file_check"
                        && e["details"]["round"] == 1
                })
        }
        _ => false,
    }
}

// One import and two trials produce 18 records. Each VM then needs
// stop/remove intent and receipt, followed by a removal pair per disk.
const FIRST_PAIR: usize = 4 + 2 * 7;
const RETIRED_PAIR: usize = FIRST_PAIR + 2 * 4 + 2 * 2;

fn retired_pair(trace: &[Value]) -> bool {
    if trace.len() < RETIRED_PAIR {
        return false;
    }
    for (slot, i) in [1, 0].into_iter().enumerate() {
        let running = &trace[9 + 7 * i]["details"];
        let machine = &running["machine"];
        let disk = &running["disk"];
        if !machine.is_string() || !disk.is_string() || running["role"] != COPY_ORDER[i].0 {
            return false;
        }
        for (index, action, field, id) in [
            (FIRST_PAIR + slot * 4, "stop", "machine", machine),
            (
                FIRST_PAIR + slot * 4 + 2,
                "remove_machine",
                "machine",
                machine,
            ),
            (FIRST_PAIR + 8 + slot * 2, "remove_disk", "id", disk),
        ] {
            for (row, stage) in trace[index..index + 2].iter().zip(["intent", "receipt"]) {
                if row["stage"] != stage || row["action"] != action || row["details"][field] != *id
                {
                    return false;
                }
            }
        }
    }
    true
}

// Disk zero remains unattached. No second-round allocation is legal
// until both first-round VMs and both writable disks have receipts.
fn grade_progress(machines: &[OwnedMachine], disks: &[String], trace: &[Value]) -> Option<usize> {
    let n = machines.len();
    let (offset, start) = if trace.len() <= FIRST_PAIR {
        (0, 4)
    } else if retired_pair(trace) {
        (2, RETIRED_PAIR)
    } else {
        return None;
    };
    if n > 2
        || disks.len() != n + 1
        || trace.len() != start + n * 7
        || trace[1]["action"] != "import_image"
        || trace[1]["details"]["source"] != GRADE_IMAGE
        || trace[3]["action"] != "disk_ready"
        || trace[3]["details"]["role"] != TEMPLATE
        || trace[3]["details"]["disk"] != disks[0]
    {
        return None;
    }
    machines
        .iter()
        .enumerate()
        .all(|(i, m)| {
            let (prior, side, round) = COPY_ORDER[offset + i];
            let copy = &trace[start + 7 * i];
            let running = &trace[start + 7 * i + 5]["details"];
            let trial = &trace[start + 7 * i + 6];
            m.attachments.is_none()
                && m.boot == disks[i + 1]
                && !disks[..=i].contains(&m.boot)
                && !machines[..i].iter().any(|other| other.id == m.id)
                && copy["action"] == "copy_disk"
                && copy["details"]["role"] == prior
                && copy["details"]["source"] == disks[0]
                && running["role"] == prior
                && running["machine"] == m.id
                && running["disk"] == m.boot
                && trial["stage"] == "observed"
                && trial["action"] == "grade_trial"
                && trial["details"]["side"] == side
                && trial["details"]["round"] == round
                && trial["details"]["isolation"] == true
        })
        .then_some(offset + n)
}

fn grade_copy_ready(
    role: &str,
    machines: &[OwnedMachine],
    disks: &[String],
    trace: &[Value],
) -> bool {
    machines.len() < 2
        && grade_progress(machines, disks, trace)
            .and_then(|i| COPY_ORDER.get(i))
            .is_some_and(|r| r.0 == role)
}

pub(super) fn single_boot_vm_matches(vm: &virtax::Machine, role: &str, token: &str) -> bool {
    settled(vm)
        && vm.from.is_none()
        && vm.name == format!("tomo-{role}")
        && vm.labels.len() == 2
        && vm.phase == Phase::Running
        && vm.shape.cpus == 1
        && vm.shape.memory == Bytes::mib(512)
        && vm.shape.kind == virtax::Kind::Oci
        && vm.shape.devices.len() == 1
        && vm.wanted == Phase::Running
        && vm.on.is_some()
        && vm.labels.get("tomo-run").map(String::as_str) == Some(token)
        && vm.labels.get("tomo").map(String::as_str) == Some(role)
}

pub(super) fn check_owned_disk(disk: &virtax::Disk, role: &str, token: &str) -> R<()> {
    if disk.name != format!("tomo-{role}")
        || disk.labels.len() != 2
        || disk.labels.get("tomo-run").map(String::as_str) != Some(token)
        || disk.labels.get("tomo").map(String::as_str) != Some(role)
        || !matches!(disk.state, DiskState::Ready)
        || disk.frozen
        || disk.doubtful.is_some()
        || disk.size.whole() == 0
    {
        return Err("disk identity or state mismatch".into());
    }
    Ok(())
}

enum Resume {
    Normal,
    Repair(String),
    InterruptReceipt,
    ObserveChild,
}

pub struct Lab {
    pub client: Client,
    journal: File,
    native: super::native::Native,
    pub(super) trace: Vec<Value>,
    started: Instant,
    machines: Vec<OwnedMachine>,
    disks: Vec<String>,
    point: Option<String>,
    earlier_points: Vec<(String, String)>,
    inspector_sizes: Option<[u64; 2]>,
    frozen: Option<String>,
    closed: bool,
    pub token: String,
    pub drop_boot_receipt: bool,
    ledger_disks: Option<[String; 2]>,
}

pub(super) fn endpoint(pin: Option<&str>, supplied: &str) -> R<Api> {
    let ip = pin
        .ok_or("live adapter built without TOMO_LAB_IPV4")?
        .parse::<Ipv4Addr>()
        .map_err(|_| "invalid private lab pin")?;
    if !ip.is_private() || supplied != format!("http://{ip}:7400") {
        return Err("explicit pinned private lab endpoint required".into());
    }
    // Api::Own takes an IP only and the pinned client supplies port 7400.
    ip.to_string()
        .parse()
        .map_err(|_| "invalid Virtax IP".into())
}

// One submission per mutation. Expiring this deadline does not cancel remote work.
pub(super) async fn sdk<T>(
    action: &str,
    op: impl IntoFuture<Output = Result<T, virtax::Error>>,
) -> R<T> {
    timeout(Duration::from_secs(120), op.into_future())
        .await
        .map_err(|_| format!("{action} deadline exceeded, outcome unknown"))?
        .map_err(|error| match error.class() {
            Some(class) => format!("{action} failed ({class})"),
            None => format!("{action} transport error, outcome unknown"),
        })
}

async fn empty(client: &Client) -> R<u32> {
    let version = sdk("version", client.version()).await?;
    tomo_inventory::require_runtime(&version)?;
    let machines = sdk("list machines", client.machines().list()).await?;
    let disks = sdk("list disks", client.disks().list()).await?;
    #[cfg(feature = "disk-pool")]
    let disks = super::disk_pool::workload(disks, &machines)?;
    let counts = [
        machines.len(),
        disks.len(),
        sdk("list points", client.points().list()).await?.len(),
        sdk("list networks", client.networks().list()).await?.len(),
    ];
    if counts != [0; 4] {
        return Err(format!(
            "nonempty inventory (machines, disks, points, networks): {counts:?}"
        ));
    }
    Ok(version.rules)
}

async fn stable(client: &Client) -> R<u32> {
    let rules = empty(client).await?;
    if empty(client).await? != rules {
        return Err("cluster rules changed during inventory".into());
    }
    Ok(rules)
}

fn valid_branch(role: &str, restore: bool) -> bool {
    matches!((role, restore), ("A" | "B" | "D", true) | ("cold", false))
}

fn restore(
    client: &Client,
    token: &str,
    point: &str,
    disk: &virtax::Disk,
    role: &str,
    reject: bool,
) -> impl IntoFuture<Output = Result<virtax::Machine, virtax::Error>> + use<> {
    let name = if reject {
        "x".repeat(super::unsealed::NAME_BYTES)
    } else {
        format!("tomo-{role}")
    };
    client
        .machines()
        .create_from_point(point, &disk.id)
        .name(name)
        .label("tomo", role)
        .label("tomo-run", token)
}

// Run only after the ledger, original descriptor and live inventory agree.
// Read back the exact bytes before permitting a single cleanup dispatch.
fn repair_projection(file: &mut File, offset: u64, line: &[u8]) -> R<()> {
    let failed = |_| "receipt projection repair failed";
    file.write_all(line).map_err(failed)?;
    file.sync_all().map_err(failed)?;
    file.seek(std::io::SeekFrom::Start(offset))
        .map_err(failed)?;
    let mut actual = Vec::new();
    file.take(line.len() as u64 + 1)
        .read_to_end(&mut actual)
        .map_err(failed)?;
    if actual != line {
        return Err("receipt projection readback mismatch".into());
    }
    Ok(())
}

async fn withhold_reply<T>(request: impl std::future::Future<Output = R<T>>) -> R<()> {
    // Bound the controller wait independently from the SDK operation.
    // The fault injector holds delivery until after the receiver closes.
    // Only a successful SDK call and a failed delivery qualify.
    let (mut tx, rx) = tokio::sync::oneshot::channel();
    let provider = async {
        let machine = request.await?;
        tx.closed().await;
        if tx.send(machine).is_ok() {
            return Err("restore reply unexpectedly delivered".to_string());
        }
        Ok(())
    };
    let (outcome, delivery) = tokio::join!(provider, timeout(Duration::from_millis(250), rx));
    outcome?;
    if delivery.is_ok() {
        return Err("expected restore deadline".into());
    }
    Err("restore response deadline expired".into())
}

impl Lab {
    async fn session() -> R<(Client, File)> {
        let endpoint = endpoint(
            option_env!("TOMO_LAB_IPV4"),
            &env::var("VIRTAX_API").map_err(|_| "VIRTAX_API required")?,
        )?;
        let key = env::var("VIRTAX_API_KEY")
            .map_err(|_| "VIRTAX_API_KEY required")?
            .parse::<ApiKey>()
            .map_err(|_| "invalid key")?;
        let dir = File::open(".").map_err(|_| "cannot open working directory")?;
        if dir
            .metadata()
            .map_err(|_| "cannot check working directory")?
            .permissions()
            .mode()
            & 0o077
            != 0
        {
            return Err("use a fresh private working directory (0700)".into());
        }
        let client = sdk("connect", Client::connect(&endpoint, key)).await?;
        Ok((client, dir))
    }

    pub async fn resume(
        machine: &str,
        disk: &str,
        token: &str,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        let native = super::native::Native::open(token, Some(&receipts.text))?;
        if !native.settled() && !native.pending_target("boot", "parent") {
            return Err("unexpected parent ledger state".into());
        }
        let (client, _) = Self::session().await?;
        super::inspect::inspect(&client, machine, disk, token).await?;
        let journal = receipts.into_journal()?;
        Ok(Self {
            client,
            journal,
            native,
            trace: Vec::new(),
            started: Instant::now(),
            machines: vec![OwnedMachine::new(machine, disk)],
            disks: vec![disk.into()],
            point: None,
            earlier_points: vec![],
            inspector_sizes: None,
            frozen: None,
            closed: false,
            drop_boot_receipt: false,
            ledger_disks: None,
            token: token.into(),
        })
    }

    pub(super) async fn resume_branch(
        trace: Vec<Value>,
        mut receipts: super::receipts::Receipts,
        mode: super::branch::Mode,
    ) -> R<Self> {
        use super::branch::Mode;
        let cut = match mode {
            Mode::Resume => 56,
            Mode::ResumeInspection | Mode::RefuseInspection => 69,
            Mode::ResumeScan | Mode::InterruptRetirement | Mode::DisconnectStop => 68,
            Mode::DisconnectRetirement if matches!(trace.len(), 68 | 70) => trace.len(),
            Mode::ResumePendingStop => 70,
            Mode::DisconnectDisk(next @ (74 | 76 | 78))
                if matches!(trace.len(), 68 | 70 | 72 | 74 | 76) && trace.len() < next =>
            {
                trace.len()
            }
            Mode::ResumePendingDisk if matches!(trace.len(), 74 | 76 | 78) => trace.len(),
            Mode::ResumePendingRetirement => 72,
            Mode::ResumeRetirement => 73,
            _ => return Err("invalid branch resume mode".into()),
        };
        if trace.len() != cut {
            return Err("wrong inspector recovery mode".into());
        }
        let stopped = cut == 70;
        let pending = cut == 72;
        let disk_pending = matches!(cut, 74 | 76 | 78);
        let removed = disk_pending || pending || mode == Mode::ResumeRetirement;
        let retire = cut == 68 || stopped || removed;
        let expected = super::branch_inspect::Expected::from_trace(&trace)?;
        if !receipts.text.ends_with('\n')
            || !trace
                .iter()
                .map(Value::to_string)
                .eq(receipts.text.split_terminator('\n'))
        {
            return Err("branch prefix changed".into());
        }
        let mut machines = expected
            .machines
            .iter()
            .map(|(id, boot)| OwnedMachine::new(id, boot))
            .collect::<Vec<_>>();
        let mut disks = expected.machines.map(|(_, boot)| boot.to_owned()).to_vec();
        let inspector_sizes = expected.inspector.as_ref().and_then(|prior| {
            if !removed {
                machines.push(OwnedMachine::first_inspector(prior.id, prior.disks));
            }
            let retained = prior.retained_disks;
            disks.extend(prior.disks[..retained].iter().copied().map(str::to_owned));
            prior.copy_sizes()
        });
        if !proof_lineage(&machines, &disks, &trace, &expected.points) {
            return Err("wrong branch capture lineage".into());
        }
        if cut == 69 || stopped || removed {
            // A prior writer can die after the final newline but before fsync.
            // Establish durability before Native::open advances the writer fence.
            receipts.sync_verified_prefix()?;
        }
        let token = expected.token.to_owned();
        let target = match &expected.inspector {
            Some(first) if disk_pending => {
                Some(("remove_disk", first.disks[first.retained_disks].to_owned()))
            }
            Some(first) if stopped => Some(("stop", first.id.to_owned())),
            Some(first) if pending => Some(("remove_machine", first.id.to_owned())),
            _ if stopped || pending || disk_pending => return Err("missing inspector".into()),
            _ => None,
        };
        let native = if stopped {
            super::native::Native::open_pending_stop(&token, &receipts.text)?
        } else if disk_pending {
            super::native::Native::open_pending_disk(&token, &receipts.text)?
        } else if pending {
            super::native::Native::open_pending_retirement(&token, &receipts.text)?
        } else if removed {
            super::native::Native::open_retirement(&token, &receipts.text)?
        } else {
            super::native::Native::open(&token, Some(&receipts.text))?
        };
        let matches_prefix = match &target {
            Some((action, id)) => native.pending_target(action, id),
            None => native.settled(),
        };
        if !matches_prefix || native.restore_dispatches()? != 3 {
            return Err("unexpected branch ledger state".into());
        }
        let (client, _) = Self::session().await?;
        expected.inspect(&client).await?;
        // A missing or changed guest observation must leave the retained graph
        // intact. Only admit the lab to the normal cleanup path after this read.
        if let Some(first) = &expected.inspector
            && let Some(sizes) = first.copy_sizes()
        {
            super::file_probe::verify_retained(
                &trace,
                first.id,
                super::attachment::sample_devices(&client, first.id, sizes),
            )
            .await?;
        }
        // Refuse only after real graph and device checks. Never construct a
        // cleanup-capable Lab or re-run a scan on this path.
        let journal = receipts.into_journal()?;
        if cut == 68 {
            native.admit_retirement()?;
        } else if !retire {
            native.admit_branch(mode == Mode::RefuseInspection)?;
        }
        let [origin, left, (point, frozen)] =
            expected.points.map(|(p, d)| (p.to_owned(), d.to_owned()));
        let mut lab = Self {
            client,
            journal,
            native,
            trace,
            started: Instant::now(),
            machines,
            disks,
            point: Some(point),
            earlier_points: vec![origin, left],
            inspector_sizes,
            frozen: Some(frozen),
            closed: retire,
            drop_boot_receipt: false,
            ledger_disks: None,
            token,
        };
        // Keep normal cleanup disarmed until the old scanner and its private
        // disks are gone and two fresh reads confirm the original graph.
        if retire {
            if let Some(("stop", id)) = target {
                lab.record(
                    "receipt",
                    "stop",
                    json!({"machine":id,"recovered":true,"stopped_reads":2}),
                )?;
                lab.retire_inspector(mode).await?;
            } else if let Some((action, id)) = target {
                // Both SDK inventories already exclude this target. Never reissue its deletion.
                let key = if disk_pending { "id" } else { "machine" };
                lab.record(
                    "receipt",
                    action,
                    json!({(key): id, "recovered": true, "absent_reads": 2}),
                )?;
            } else if !removed {
                lab.retire_inspector(mode).await?;
                if mode == Mode::InterruptRetirement {
                    return super::unsealed::kill();
                }
            }
            let interrupt_at = match mode {
                Mode::DisconnectDisk(next) => Some(next),
                _ => None,
            };
            lab.retire_inspector_disks(interrupt_at).await?;
            lab.closed = false;
        }
        Ok(lab)
    }

    async fn retire_inspector(&mut self, mode: super::branch::Mode) -> R<()> {
        use super::branch::Mode;
        let stopped = self.trace.len() == 71;
        let machine = self.machines.last().cloned().ok_or("missing inspector")?;
        let Some((Inspector::First, [left, right])) = &machine.attachments else {
            return Err("wrong retirement target".into());
        };
        if !self.closed
            || self.inspector_sizes.is_some()
            || !matches!(self.trace.len(), 68 | 71)
            || !self.native.settled()
            || self.machines.len() != 6
            || self.disks.len() != 8
            || self.disks[5..] != [machine.boot.as_str(), left.as_str(), right.as_str()]
        {
            return Err("invalid inspector retirement".into());
        }
        if !stopped {
            self.record(
                "observed",
                "scan_abandoned",
                json!({"machine":machine.id,"round":1}),
            )?;
        }
        if matches!(mode, Mode::DisconnectStop | Mode::DisconnectRetirement) {
            #[cfg(feature = "fault-drills")]
            {
                let (policy, cut, action) = match (mode, stopped) {
                    (Mode::DisconnectStop, false) => (StopPolicy::DisconnectStop, 70, "stop"),
                    (Mode::DisconnectRetirement, true) => {
                        (StopPolicy::DisconnectStoppedRemoval, 72, "remove_machine")
                    }
                    (Mode::DisconnectRetirement, false) => {
                        (StopPolicy::Disconnect, 72, "remove_machine")
                    }
                    _ => return Err("invalid retirement disconnect".into()),
                };
                self.submit_removal(&machine, policy).await?;
                if self.trace.len() == cut && self.native.pending_target(action, &machine.id) {
                    return super::unsealed::kill();
                }
            }
            return Err("unverified inspector disconnect".into());
        }
        let policy = if stopped {
            StopPolicy::AlreadyStopped
        } else {
            StopPolicy::RequireRunning
        };
        self.submit_removal(&machine, policy).await?;
        self.record("receipt", "remove_machine", json!({"machine":machine.id}))?;
        self.machines.pop();
        Ok(())
    }

    // All paths require a complete removal receipt. A new writer has
    // already verified the surviving graph and remaining disks.
    async fn retire_inspector_disks(&mut self, interrupt_at: Option<usize>) -> R<()> {
        if !self.closed
            || !matches!(
                (self.trace.len(), self.disks.len()),
                (73, 8) | (75, 7) | (77, 6) | (79, 5)
            )
            || self.machines.len() != 5
            || !self.native.settled()
        {
            return Err("invalid retained inspector disks".into());
        }
        let running = &self.trace[67]["details"];
        for (disk, key) in self.disks[5..].iter().zip(["disk", "left", "right"]) {
            if running[key] != *disk {
                return Err("retained disk identity changed".into());
            }
        }
        while self.disks.len() > 5 {
            let id = self.disks.last().ok_or("missing inspector disk")?.clone();
            if interrupt_at == Some(self.trace.len() + 1) {
                #[cfg(feature = "fault-drills")]
                {
                    self.record("intent", "remove_disk", json!({"id":id}))?;
                    super::transport_fault::disconnect_remove_disk(&id).await?;
                    if Some(self.trace.len()) == interrupt_at
                        && self.native.pending_target("remove_disk", &id)
                    {
                        return super::unsealed::kill();
                    }
                }
                return Err("unverified inspector disk disconnect".into());
            }
            self.remove_storage(&id, false).await?;
            self.disks.pop();
        }
        if self.trace.len() != 79 || !self.native.settled() {
            return Err("incomplete inspector retirement".into());
        }
        super::branch_inspect::Expected::from_trace(&self.trace[..56])?
            .inspect(&self.client)
            .await
    }

    fn retired_identity(&self, id: &str) -> bool {
        was_removed(&self.trace, id)
            || self
                .trace
                .get(68)
                .is_some_and(|row| row["action"] == "scan_abandoned")
                && ["machine", "disk", "left", "right"]
                    .iter()
                    .any(|key| self.trace[67]["details"][*key] == id)
    }

    pub async fn connect() -> R<Self> {
        Self::connect_with(super::native::token()?).await
    }
    pub async fn connect_with(token: String) -> R<Self> {
        let (client, dir) = Self::session().await?;
        let rules = stable(&client).await?;
        let journal = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open("lab.jsonl")
            .map_err(|_| "cannot create a new lab.jsonl")?;
        let native = super::native::Native::open(&token, None)?;
        dir.sync_all()
            .map_err(|_| "cannot sync working directory")?;
        let mut lab = Self {
            client,
            journal,
            native,
            trace: Vec::new(),
            started: Instant::now(),
            machines: vec![],
            disks: vec![],
            point: None,
            earlier_points: vec![],
            inspector_sizes: None,
            frozen: None,
            closed: false,
            drop_boot_receipt: false,
            ledger_disks: None,
            token,
        };
        lab.record(
            "observed",
            "inventory",
            json!({"build":BUILD,"rules":rules,"empty_reads":2,"run_token":lab.token}),
        )?;
        Ok(lab)
    }

    #[cfg(feature = "fault-drills")]
    pub(super) fn interrupt_projection(&mut self, torn: bool) {
        self.native.interrupt_projection = Some(torn);
    }

    pub(super) fn record(&mut self, stage: &str, action: &str, details: Value) -> R<()> {
        let entry = json!({"elapsed_us":self.started.elapsed().as_micros(),"stage":stage,"action":action,"details":details});
        let entry = self.native.record(&mut self.journal, entry)?;
        self.trace.push(entry);
        Ok(())
    }

    /// Two independent fresh imports in one exclusive lab. Neither grade
    /// VM can inherit a captured Point or a disk from the other trial.
    pub(super) async fn grade_machine(&mut self, side: &str) -> R<String> {
        if self.closed
            || !self.native.settled()
            || self.point.is_some()
            || !self.earlier_points.is_empty()
            || self.frozen.is_some()
        {
            return Err("invalid grading lifecycle".into());
        }
        let role = match (side, self.machines.as_slice(), self.disks.as_slice()) {
            ("left", [], []) => "gradeleft",
            ("right", [left], [boot])
                if left.boot == *boot
                    && left.attachments.is_none()
                    && self.trace.last().is_some_and(|r| {
                        r["stage"] == "observed"
                            && r["action"] == "grade_trial"
                            && r["details"]["side"] == "left"
                    }) =>
            {
                "graderight"
            }
            _ => return Err("unexpected grading order".into()),
        };
        self.launch(role, false, "exec sleep 1200").await
    }

    /// Keep the pinned image unattached throughout this exclusive lab.
    pub(super) async fn grade_template(&mut self) -> R<()> {
        if self.closed
            || !self.native.settled()
            || self.point.is_some()
            || !self.earlier_points.is_empty()
            || self.frozen.is_some()
            || !self.machines.is_empty()
            || !self.disks.is_empty()
            || self.trace.len() != 1
            || self.trace[0]["action"] != "inventory"
        {
            return Err("template requires fresh grading lab".into());
        }
        let template = self.prepare_disk_from(TEMPLATE, None).await?;
        check_owned_disk(&template, TEMPLATE, &self.token)
    }

    // Check the whole exclusive inventory before changing ownership. This
    // also catches a retired resource that reappears after its receipt.
    async fn grade_inventory(&self, offset: usize) -> R<virtax::Disk> {
        tomo_inventory::require_runtime(&sdk("grading version", self.client.version()).await?)?;
        let live = sdk("verify grading VMs", self.client.machines().list()).await?;
        let mut disks = sdk("verify grading disks", self.client.disks().list()).await?;
        #[cfg(feature = "disk-pool")]
        {
            disks = super::disk_pool::workload(disks, &live)?;
        }
        if live.len() != self.machines.len()
            || disks.len() != self.disks.len()
            || !sdk("verify grading points", self.client.points().list())
                .await?
                .is_empty()
            || !sdk("verify grading networks", self.client.networks().list())
                .await?
                .is_empty()
        {
            return Err("unexpected grading inventory".into());
        }
        for (i, m) in self.machines.iter().enumerate() {
            let role = COPY_ORDER[offset + i].0;
            if !live.iter().any(|vm| {
                m.confirms(vm, &self.token)
                    && single_boot_vm_matches(vm, role, &self.token)
                    && vm.moving.is_none()
                    && vm.arriving.is_none()
                    && vm.called_off.is_none()
            }) {
                return Err("grading attachment changed".into());
            }
        }
        for (i, id) in self.disks.iter().enumerate().rev() {
            let role = if i == 0 {
                TEMPLATE
            } else {
                COPY_ORDER[offset + i - 1].0
            };
            let index = disks
                .iter()
                .position(|d| d.id.as_str() == id)
                .ok_or("missing grading disk")?;
            let disk = disks.swap_remove(index);
            check_owned_disk(&disk, role, &self.token)?;
            if i == 0 {
                return Ok(disk);
            }
        }
        Err("missing template".into())
    }

    pub(super) async fn retire_grade_pair(&mut self) -> R<()> {
        if self.closed
            || !self.native.settled()
            || self.point.is_some()
            || !self.earlier_points.is_empty()
            || self.frozen.is_some()
            || self.machines.len() != 2
            || grade_progress(&self.machines, &self.disks, &self.trace) != Some(2)
        {
            return Err("expected one completed grading pair".into());
        }
        // Keep cleanup disarmed through every await. A timeout or ambiguous
        // receipt must never trigger a second removal attempt.
        self.closed = true;
        self.grade_inventory(0).await?;
        while let Some(machine) = self.machines.last().cloned() {
            self.remove_machine(&machine).await?;
            self.machines.pop();
        }
        self.grade_inventory(0).await?;
        while self.disks.len() > 1 {
            let id = self.disks.last().ok_or("missing grading copy")?.clone();
            self.remove_storage(&id, false).await?;
            self.disks.pop();
        }
        if !self.native.settled() || !retired_pair(&self.trace) {
            return Err("incomplete grading retirement".into());
        }
        self.grade_inventory(2).await?;
        self.closed = false;
        Ok(())
    }

    pub(super) async fn grade_copy(&mut self, role: &str) -> R<String> {
        if self.closed
            || !self.native.settled()
            || self.point.is_some()
            || !self.earlier_points.is_empty()
            || self.frozen.is_some()
            || !grade_copy_ready(role, &self.machines, &self.disks, &self.trace)
        {
            return Err("unexpected template grading order".into());
        }
        let offset = if self.trace.len() >= RETIRED_PAIR {
            2
        } else {
            0
        };
        self.closed = true;
        let template = self.grade_inventory(offset).await?;
        self.closed = false;
        let id = self.disks[0].clone();
        let disk = self.prepare_disk_from(role, Some(id)).await?;
        check_owned_disk(&disk, role, &self.token)?;
        if disk.size != template.size || disk.architecture != template.architecture {
            return Err("grading copy size or architecture changed".into());
        }
        self.launch_prepared(role, false, "exec sleep 1200", None, disk)
            .await
    }

    /// Resume only the cleanup suffix. Neither a missing grade nor a
    /// machine whose removal was acknowledged is started a second time.
    pub(super) async fn resume_grade(
        state: &super::grade_recovery::State,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        Self::resume_grading_cleanup(super::grade_inspect::Expected::fixed(state)?, receipts).await
    }

    pub(super) async fn resume_template(
        state: &super::template_recovery::State,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        Self::resume_grading_cleanup(super::grade_inspect::Expected::template(state)?, receipts)
            .await
    }

    async fn resume_grading_cleanup(
        state: super::grade_inspect::Expected<'_>,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        let native = super::native::Native::open(state.token, Some(&receipts.text))?;
        if !native.settled() || native.restore_dispatches()? != 0 {
            return Err("unresolved grading lifecycle".into());
        }
        Self::verified_cleanup(state, receipts, native).await
    }

    pub(super) async fn resume_ledger_cleanup(
        original: &super::grade_recovery::State,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        use super::native::Native;
        let state = super::grade_inspect::Expected::ledger(original)?;
        let (native, id) = match original.cut {
            18 => (
                Native::open_ledger_cleanup(state.token, &receipts.text)?,
                &original.machines[1],
            ),
            22 => (
                Native::open_ledger_second(state.token, &receipts.text)?,
                &original.machines[0],
            ),
            _ => return Err("expected pending ledger removal".into()),
        };
        if native.restore_dispatches()? != 0 || !native.pending_target("remove_machine", id) {
            return Err("unexpected pending ledger removal".into());
        }
        // Retain the two owned disks even when no machines remain. Only two
        // identical inventories at the expected cut authorize a receipt.
        let mut lab = Self::verified_cleanup(state, receipts, native).await?;
        if let Some(left) = lab.machines.first_mut() {
            left.seeded_role = Some(super::grade_inspect::LEDGER_ROLES[0]);
        }
        lab.ledger_disks = Some(original.disks.clone());
        lab.record(
            "receipt",
            "remove_machine",
            json!({"machine":id,"recovered":true,"absent_reads":2}),
        )?;
        Ok(lab)
    }

    pub(super) async fn interrupt_ledger_recovery(&mut self) -> R<()> {
        let [left] = self.machines.as_slice() else {
            return Err("missing sole left ledger grader".into());
        };
        if !cfg!(feature = "fault-drills")
            || self.closed
            || !self.native.settled()
            || left.seeded_role != Some(super::grade_inspect::LEDGER_ROLES[0])
            || self
                .ledger_disks
                .as_ref()
                .is_none_or(|ids| ids.as_slice() != self.disks)
            || self.trace.len() != 1
            || self.trace[0]["stage"] != "receipt"
            || self.trace[0]["action"] != "remove_machine"
            || self.trace[0]["details"]["operation"] != 18
            || self.trace[0]["details"]["recovered"] != true
        {
            return Err("unexpected ledger recovery drill state".into());
        }
        let left = left.clone();
        self.closed = true;
        self.submit_removal(&left, StopPolicy::RequireRunning)
            .await?;
        if self.trace.len() != 4 || !self.native.pending_target("remove_machine", &left.id) {
            return Err("missing second ledger removal dispatch".into());
        }
        eprintln!("ledger-second-pending");
        tokio::time::sleep(Duration::from_secs(120)).await;
        Err("missed second ledger interruption".into())
    }

    pub(super) async fn resume_seeded_cleanup(
        original: &super::grade_recovery::State,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        let state = super::grade_inspect::Expected::seeded_after_removal(original)?;
        let native = super::native::Native::open_seeded_cleanup(state.token, &receipts.text)?;
        let id = &original.machines[1];
        if native.restore_dispatches()? != 0 || !native.pending_target("remove_machine", id) {
            return Err("unexpected pending seeded removal".into());
        }
        // Reconcile the outstanding intent without issuing a second RPC.
        let mut lab = Self::verified_cleanup(state, receipts, native).await?;
        lab.record(
            "receipt",
            "remove_machine",
            json!({"machine":id,"recovered":true,"absent_reads":2}),
        )?;
        Ok(lab)
    }

    pub(super) async fn resume_template_cleanup(
        original: &super::template_recovery::State,
        receipts: super::receipts::Receipts,
        delta: usize,
    ) -> R<Self> {
        let state = super::grade_inspect::Expected::after_removal(original, delta)?;
        let native = super::native::Native::open_template_cleanup(
            state.token,
            &receipts.text,
            original.cut,
        )?;
        let pending = match delta {
            2 => Some(("stop", "machine", &original.machines[1])),
            6 => Some(("stop", "machine", &original.machines[0])),
            4 => Some(("remove_machine", "machine", &original.machines[1])),
            10 => Some(("remove_disk", "id", &original.disks[2])),
            14 => Some(("remove_disk", "id", &original.disks[0])),
            _ => None,
        };
        if native.restore_dispatches()? != 0
            || !match pending {
                Some((action, _, id)) => native.pending_target(action, id),
                None => native.settled(),
            }
        {
            return Err("unexpected outstanding cleanup operation".into());
        }
        // The reduced graph must match twice, including when no disks remain.
        let mut lab = Self::verified_cleanup(state, receipts, native).await?;
        if let Some((action, field, id)) = pending {
            let proof = if action == "stop" {
                "stopped_reads"
            } else {
                "absent_reads"
            };
            lab.record(
                "receipt",
                action,
                json!({(field):id,"recovered":true,(proof):2}),
            )?;
        }
        Ok(lab)
    }

    async fn verified_cleanup(
        state: super::grade_inspect::Expected<'_>,
        receipts: super::receipts::Receipts,
        native: super::native::Native,
    ) -> R<Self> {
        let (client, _) = Self::session().await?;
        super::grade_inspect::inspect(&client, &state).await?;
        Ok(Self {
            client,
            journal: receipts.into_journal()?,
            native,
            trace: Vec::new(),
            started: Instant::now(),
            machines: state
                .machines
                .iter()
                .zip(state.boots())
                .map(|(id, disk)| OwnedMachine::new(id, disk))
                .collect(),
            disks: state.disks.to_vec(),
            point: None,
            earlier_points: vec![],
            inspector_sizes: None,
            frozen: None,
            closed: false,
            drop_boot_receipt: false,
            ledger_disks: None,
            token: state.token.to_owned(),
        })
    }

    fn check_template_drill(&self) -> R<()> {
        if !cfg!(feature = "fault-drills")
            || self.closed
            || !self.native.settled()
            || self.machines.len() != 2
            || self.disks.len() != 3
            || self.trace.len() != 1
            || self.trace[0]["action"] != "grade_aborted"
        {
            return Err("unexpected template drill state".into());
        }
        Ok(())
    }

    pub(super) async fn disconnect_template_removal(&mut self) -> R<()> {
        self.check_template_drill()?;
        self.disconnect_second_removal().await
    }

    pub(super) fn bind_seeded_graders(&mut self, state: &super::grade_recovery::State) -> R<()> {
        if state.cut != 15 || !matches!(self.machines.len(), 1 | 2) {
            return Err("unexpected seeded machine count".into());
        }
        for (index, machine) in self.machines.iter_mut().enumerate() {
            if !machine.matches(&state.machines[index], Some(&state.disks[index])) {
                return Err("seeded grading identity mismatch".into());
            }
            machine.seeded_role = Some(super::grade_inspect::ROLES[index]);
        }
        Ok(())
    }

    pub(super) async fn disconnect_seeded_removal(&mut self) -> R<()> {
        if !cfg!(feature = "fault-drills")
            || self.closed
            || !self.native.settled()
            || self.machines.len() != 2
            || self.disks.len() != 2
            || !self.trace.is_empty()
        {
            return Err("unexpected seeded cleanup drill state".into());
        }
        self.disconnect_second_removal().await
    }

    async fn disconnect_second_removal(&mut self) -> R<()> {
        #[cfg(feature = "fault-drills")]
        {
            tomo_inventory::require_runtime(
                &sdk("pre-cleanup version", self.client.version()).await?,
            )?;
            self.closed = true;
            let before = self.trace.len();
            let machine = self.machines[1].clone();
            self.submit_removal(&machine, StopPolicy::Disconnect)
                .await?;
            if self.trace.len() == before + 3
                && self.native.pending_target("remove_machine", &machine.id)
            {
                return Ok(());
            }
        }
        Err("unverified removal disconnect".into())
    }

    pub(super) async fn interrupt_template_cleanup(&mut self, delta: usize) -> R<()> {
        self.check_template_drill()?;
        if !matches!(delta, 2..=7 | 10 | 11 | 14 | 15) {
            return Err("invalid cleanup interruption".into());
        }
        tomo_inventory::require_runtime(&sdk("pre-cleanup version", self.client.version()).await?)?;
        self.closed = true;
        for machine in self.machines.clone().iter().rev() {
            self.submit_removal(machine, StopPolicy::Drill(delta))
                .await?;
            if self.trace.len() == delta {
                return super::unsealed::kill();
            }
            self.record("receipt", "remove_machine", json!({"machine":machine.id}))?;
            if self.trace.len() == delta {
                return super::unsealed::kill();
            }
        }
        for id in self.disks.clone().iter().rev() {
            self.submit_storage_removal(id, false).await?;
            if self.trace.len() == delta {
                return super::unsealed::kill();
            }
            self.record("receipt", "remove_disk", json!({"id":id}))?;
            if self.trace.len() == delta {
                return super::unsealed::kill();
            }
        }
        Err("missed template cleanup interruption".into())
    }

    pub(super) async fn interrupt_ledger_removal(&mut self) -> R<()> {
        use super::grade_inspect::{Expected, LEDGER_ROLES};
        if !cfg!(feature = "fault-drills")
            || self.closed
            || !self.native.settled()
            || self.machines.len() != 2
            || self.disks.len() != 2
            || self.point.is_some()
            || !self.earlier_points.is_empty()
            || self.frozen.is_some()
            || self.trace.len() != 15
        {
            return Err("unexpected ledger cleanup drill state".into());
        }
        for (slot, role) in LEDGER_ROLES.iter().enumerate() {
            let trial = &self.trace[7 + 7 * slot];
            let machine = &self.machines[slot];
            if trial["stage"] != "observed"
                || trial["action"] != "repo_grade"
                || trial["details"]["role"] != *role
                || trial["details"]["machine"] != machine.id
                || machine.boot != self.disks[slot]
                || machine.attachments.is_some()
            {
                return Err("ledger trial identity mismatch".into());
            }
        }
        self.closed = true;
        let state = super::grade_recovery::State {
            token: self.token.clone(),
            machines: std::array::from_fn(|i| self.machines[i].id.clone()),
            disks: std::array::from_fn(|i| self.disks[i].clone()),
            cut: 15,
        };
        super::grade_inspect::inspect(&self.client, &Expected::ledger(&state)?).await?;
        let mut right = self.machines[1].clone();
        right.seeded_role = Some(LEDGER_ROLES[1]);
        self.submit_removal(&right, StopPolicy::RequireRunning)
            .await?;
        if self.trace.len() != 18 || !self.native.pending_target("remove_machine", &right.id) {
            return Err("missing ledger removal dispatch".into());
        }
        // Signal only after checking the actual response. The supervisor
        // kills this process before the response is committed to SQLite.
        eprintln!("ledger-removal-pending");
        tokio::time::sleep(Duration::from_secs(120)).await;
        Err("missed ledger interruption".into())
    }

    pub(super) async fn interrupt_grade_cleanup(&mut self) -> R<()> {
        if self.machines.len() != 2
            || self.disks.len() != 2
            || self.point.is_some()
            || !self.earlier_points.is_empty()
            || self.frozen.is_some()
            || self.trace.len() != 15
            || !self.trace.last().is_some_and(|r| {
                r["stage"] == "observed"
                    && r["action"] == "grade_trial"
                    && r["details"]["side"] == "right"
            })
            || self
                .machines
                .iter()
                .zip(&self.disks)
                .any(|(machine, disk)| machine.boot != *disk || machine.attachments.is_some())
        {
            return Err("expected two completed grade trials".into());
        }
        self.remove_owned(true).await
    }

    pub(super) async fn repo_grader(&mut self, role: &str) -> R<String> {
        let valid = match role {
            "repoleft" => {
                self.trace.len() == 1 && self.machines.is_empty() && self.disks.is_empty()
            }
            "reporight" => {
                self.trace.len() == 8
                    && self.machines.len() == 1
                    && self.disks.len() == 1
                    && self.trace[7]["action"] == "repo_grade"
                    && self.trace[7]["details"]["role"] == "repoleft"
                    && self.trace[7]["details"]["machine"] == self.machines[0].id
            }
            _ => false,
        };
        if self.closed || !self.native.settled() || self.point.is_some() || !valid {
            return Err("invalid repository grader sequence".into());
        }
        self.launch(role, false, "exec sleep 1200").await
    }

    // A disk-only branch boots a fresh kernel against a writable copy of
    // this run's frozen parent. No external disk or Point ID is accepted.
    pub(super) async fn prefix_boot(&mut self, role: &str) -> R<String> {
        if self.closed
            || !self.native.settled()
            || self.trace.len() < 2
            || self.trace[1]["action"] != "prefix_start"
            || self.machines.len() != self.disks.len()
            || !self.earlier_points.is_empty()
        {
            return Err("invalid prefix trial".into());
        }
        let strategy = self.trace[1]["details"]["strategy"]
            .as_str()
            .ok_or("missing prefix strategy")?;
        let expected = match (strategy, role) {
            ("cold-replay", "repoleft") | ("paired-restore" | "disk-copy", "repo") => (0, 2, false),
            (_, "repo") if super::prefix::repeated_rounds(strategy).is_some() => (0, 2, false),
            ("cold-replay", "reporight") => (1, 9, false),
            ("disk-copy", "repoleft") => (1, 12, true),
            ("disk-copy", "reporight") => (2, 18, true),
            _ => return Err("invalid prefix branch".into()),
        };
        let (count, events, copy) = expected;
        if super::prefix::repeated_rounds(strategy).is_some()
            && self.trace[1]["details"]["rows"] != 100000
        {
            return Err("unexpected repeated prefix size".into());
        }
        if self.machines.len() != count
            || self.trace.len() != events
            || self.point.is_some() != copy
            || self.frozen.is_some() != copy
            || (count > 0
                && (self.trace[8]["action"] != "prefix_trial"
                    || self.trace[8]["details"]["action"] != "prepare"
                    || self.trace[8]["details"]["machine"] != self.machines[0].id))
            || (copy
                && (self.trace[11]["action"] != "point_ready"
                    || self.trace[11]["details"]["point"].as_str() != self.point.as_deref()
                    || self.trace[11]["details"]["frozen_boot"].as_str() != self.frozen.as_deref()))
        {
            return Err("unexpected prefix lineage".into());
        }
        self.launch(role, false, "exec sleep 1200").await
    }

    pub(super) async fn e1_boot(&mut self, role: &str) -> R<String> {
        let valid = match role {
            "repo" | "repoleft" => {
                self.trace.len() == 2
                    && self.machines.is_empty()
                    && self.trace[1]["action"] == "e1_start"
            }
            "reporight" => {
                self.trace.len() == 9
                    && self.machines.len() == 1
                    && self.trace[1]["details"]["strategy"] == "cold-replay"
                    && self.trace[8]["details"]["machine"] == self.machines[0].id
                    && self.trace[8]["details"]["action"] == "prepare"
            }
            _ => false,
        };
        if !valid
            || self.closed
            || self.point.is_some()
            || self.frozen.is_some()
            || !self.native.settled()
            || self.disks.len() != self.machines.len()
        {
            return Err("unexpected E1 boot sequence".into());
        }
        self.launch(role, false, "exec sleep 1200").await
    }

    pub(super) async fn repo_parent(&mut self) -> R<String> {
        if self.closed || !self.native.settled() || !self.disks.is_empty() || self.trace.len() != 1
        {
            return Err("repository workload requires a fresh lab".into());
        }
        self.launch("repo", false, "exec sleep 1200").await
    }

    pub async fn parent(&mut self, worker_shell: &str) -> R<String> {
        if self.closed || !self.disks.is_empty() {
            return Err("parent already requested or lab closed".into());
        }
        self.launch("parent", false, worker_shell).await
    }

    // Both the storage probe and inspector retain multiple Points. Never
    // discard a prior receipt when the next capture times out.
    pub async fn capture_next(&mut self, parent_id: &str) -> R<()> {
        if self.machines.len() != 1
            || self.disks.len() != 1
            || self.frozen.is_none()
            || self.earlier_points.len() >= 7
            || self.closed
            || self.machines[0].id != parent_id
        {
            return Err("unexpected capture series state".into());
        }
        self.earlier_points.push((
            self.point.take().ok_or("missing previous Point")?,
            self.frozen.take().ok_or("missing frozen boot")?,
        ));
        self.capture(parent_id).await
    }

    pub async fn capture(&mut self, parent_id: &str) -> R<()> {
        if self.closed
            || self.point.is_some()
            || self.machines.first().map(|m| m.id.as_str()) != Some(parent_id)
        {
            return Err("capture requires the original parent exactly once".into());
        }
        self.capture_owned(parent_id, None).await
    }

    fn has_proof_lineage(&self) -> bool {
        let Some(current) = self.point.as_deref().zip(self.frozen.as_deref()) else {
            return false;
        };
        let points: Vec<_> = self
            .earlier_points
            .iter()
            .map(|(point, disk)| (point.as_str(), disk.as_str()))
            .chain([current])
            .collect();
        proof_lineage(&self.machines, &self.disks, &self.trace, &points)
    }

    pub(super) async fn capture_branch(&mut self, id: &str, role: &str) -> R<()> {
        let index = match (self.earlier_points.len(), role) {
            (0, "a") => 1,
            (1, "b") => 2,
            _ => return Err("unexpected branch capture order".into()),
        };
        if self.closed
            || !self.native.settled()
            || self.machines.len() != 5
            || self.disks.len() != 5
            || self.machines[index].id != id
            || !self
                .trace
                .last()
                .is_some_and(|row| ready_branch(row, role, id))
            || !self.has_proof_lineage()
        {
            return Err("branch capture requires the completed five-machine proof".into());
        }
        self.capture_owned_child(id, role, index).await
    }

    // The repository schedule starts with four machines and no prior Inspector.
    // Bind each retained Point to its own source and frozen disk receipt.
    fn repo_lineage(&self) -> bool {
        if self.machines.len() < 4
            || self.disks.len() < 4
            || self.trace.len() < 33
            || self.earlier_points.len() > 2
            || self.point.is_none()
            || self.frozen.is_none()
        {
            return false;
        }
        for (index, (role, seq)) in [("repo", 7), ("a", 17), ("b", 23), ("d", 32)]
            .into_iter()
            .enumerate()
        {
            let vm = &self.machines[index];
            let event = &self.trace[seq - 1];
            if vm.attachments.is_some()
                || vm.boot != self.disks[index]
                || event["action"] != "running"
                || event["details"]["machine"] != vm.id
                || event["details"]["disk"] != vm.boot
                || event["details"]["role"] != role
                || event["details"]["nics"] != 0
            {
                return false;
            }
        }
        let source = self.trace[32].get("details");
        if self.trace[32]["action"] != "repo_trial"
            || !source
                .is_some_and(|d| d["action"] == "tamper" && d["machine"] == self.machines[3].id)
        {
            return false;
        }
        let current = self.point.as_ref().zip(self.frozen.as_ref());
        self.earlier_points
            .iter()
            .map(|(p, f)| (p, f))
            .chain(current)
            .enumerate()
            .all(|(i, (point, frozen))| {
                let start = [8, 33, 36][i];
                let Some([intent, reply, ready]) = self.trace.get(start..start + 3) else {
                    return false;
                };
                intent["stage"] == "intent"
                    && intent["action"] == "capture"
                    && intent["details"]["parent"] == self.machines[i].id
                    && reply["stage"] == "receipt"
                    && reply["action"] == "capture"
                    && reply["details"]["parent"] == self.machines[i].id
                    && reply["details"]["point"] == *point
                    && ready["action"] == "point_ready"
                    && ready["details"]["point"] == *point
                    && ready["details"]["frozen_boot"] == *frozen
            })
    }

    pub(super) async fn capture_repo_child(&mut self, id: &str, role: &str) -> R<()> {
        let index = match (self.earlier_points.len(), role, self.trace.len()) {
            (0, "a", 33) => 1,
            (1, "b", 36) => 2,
            _ => return Err("invalid repository capture order".into()),
        };
        if self.closed
            || !self.native.settled()
            || self.machines.len() != 4
            || self.disks.len() != 4
            || !self.repo_lineage()
            || self.machines[index].id != id
        {
            return Err("invalid repository capture lineage".into());
        }
        self.capture_owned_child(id, role, index).await
    }

    async fn capture_owned_child(&mut self, id: &str, role: &str, index: usize) -> R<()> {
        let origin = self
            .earlier_points
            .first()
            .map(|(p, _)| p)
            .or(self.point.as_ref());
        let live = sdk("verify branch", self.client.machine(id).get()).await?;
        if !self.machines[index].confirms(&live, &self.token)
            || live.name != format!("tomo-{role}")
            || live.labels.len() != 2
            || live.labels.get("tomo-run") != Some(&self.token)
            || live.labels.get("tomo").map(String::as_str) != Some(role)
            || live
                .from
                .as_ref()
                .is_some_and(|p| Some(p.as_str()) != origin.map(String::as_str))
            || live.phase != Phase::Running
            || live.wanted != Phase::Running
            || live.on.is_none()
            || !settled(&live)
            || live.called_off.is_some()
        {
            return Err("branch ownership, boot or phase changed".into());
        }
        self.earlier_points.push((
            self.point.take().ok_or("missing previous Point")?,
            self.frozen.take().ok_or("missing previous boot")?,
        ));
        self.capture_owned(id, None).await
    }

    pub(super) fn checkpoint_source(&self, parent: &str) -> R<&str> {
        let [machine] = self.machines.as_slice() else {
            return Err("expected one checkpoint parent".into());
        };
        if self.closed
            || !self.native.settled()
            || self.native.generation() != 1
            || self.trace.len() != 8
            || self.trace[7]["action"] != "prepared"
            || self.trace[7]["details"]["machine"] != parent
            || machine.id != parent
            || self.disks.as_slice() != [machine.boot.as_str()]
            || self.point.is_some()
            || !self.earlier_points.is_empty()
        {
            return Err("invalid checkpoint source".into());
        }
        Ok(&machine.boot)
    }

    pub(super) async fn capture_held(
        &mut self,
        parent: &str,
        barrier: &str,
        disconnect: bool,
    ) -> R<(String, String)> {
        if self.trace.len() != 9
            || self.trace[8]["action"] != "checkpoint_held"
            || self.trace[8]["details"]["barrier"] != barrier
            || self.trace[8]["details"]["machine"] != parent
            || !self.native.settled()
            || self.closed
            || self.point.is_some()
        {
            return Err("missing checkpoint acknowledgment".into());
        }
        // An ambiguous capture must leave the held parent and evidence intact.
        self.closed = true;
        let vm = sdk("held parent", self.client.machine(parent).get()).await?;
        let [owned] = self.machines.as_slice() else {
            return Err("expected held parent".into());
        };
        if !owned.confirms(&vm, &self.token)
            || !single_boot_vm_matches(&vm, "parent", &self.token)
            || vm.moving.is_some()
            || vm.arriving.is_some()
            || vm.called_off.is_some()
            || self.trace[8]["details"]["boot"] != owned.boot
            || !sdk("pre-capture Points", self.client.points().list())
                .await?
                .is_empty()
        {
            return Err("held parent or Point inventory changed".into());
        }
        let disk = sdk("held boot", self.client.disk(owned.boot.as_str()).get()).await?;
        if disk.id.as_str() != owned.boot {
            return Err("held disk changed".into());
        }
        check_owned_disk(&disk, "parent", &self.token)?;
        if disconnect {
            #[cfg(feature = "fault-drills")]
            {
                self.record("intent", "capture", json!({"parent":parent}))?;
                super::transport_fault::disconnect_capture(parent, &self.token, barrier).await?;
                if self.trace.len() == 10 && self.native.pending_target("capture", parent) {
                    return super::unsealed::kill();
                }
            }
            return Err("capture interruption not verified".into());
        }
        self.capture_owned(parent, Some(barrier)).await?;
        let pair = (
            self.point.clone().ok_or("missing Point")?,
            self.frozen.clone().ok_or("missing frozen disk")?,
        );
        let points = sdk("checkpoint inventory", self.client.points().list()).await?;
        let [point] = points.as_slice() else {
            return Err("ambiguous checkpoint inventory".into());
        };
        if point.id.as_str() != pair.0
            || point.of.as_str() != parent
            || point.doubtful.is_some()
            || !matches!(point.state, PointState::Ready)
            || point.disks.len() != 1
            || point.disk("boot").map(|id| id.as_str()) != Some(pair.1.as_str())
            || point.labels.get("tomo-barrier").map(String::as_str) != Some(barrier)
        {
            return Err("checkpoint changed after readiness".into());
        }
        self.closed = false;
        Ok(pair)
    }

    pub(super) async fn resume_checkpoint(
        n: u32,
        pin: &str,
        secret: &[u8; 32],
        marker_key: &[u8; 32],
    ) -> R<(Self, String, String, super::checkpoint::Checkpoint)> {
        use super::{checkpoint::Checkpoint, proof};
        let mut receipts = super::receipts::Receipts::open(16384)?;
        let trace = super::branch_recovery::held_prefix(&receipts.text, n, pin, marker_key)?;
        let field = |i: usize, k: &str| {
            trace[i]["details"][k]
                .as_str()
                .map(str::to_owned)
                .ok_or("missing held identity")
        };
        let token = field(0, "run_token")?;
        let parent = field(6, "machine")?;
        let boot = field(6, "disk")?;
        #[cfg(feature = "disk-pool")]
        super::disk_pool::verify_parent(&boot)?;
        let marker = field(7, "marker")?;
        let barrier = field(8, "barrier")?;
        receipts.sync_verified_prefix()?;
        let native = super::native::Native::open_pending_capture(&token, &receipts.text)?;
        if !native.pending_target("capture", &parent) || native.restore_dispatches()? != 0 {
            return Err("wrong pending checkpoint".into());
        }
        let (client, _) = Self::session().await?;
        let (point, frozen) =
            super::checkpoint_inspect::discover(&client, &token, &parent, &boot, &barrier).await?;
        let mut lab = Self {
            client,
            journal: receipts.into_journal()?,
            native,
            trace,
            started: Instant::now(),
            machines: vec![OwnedMachine::new(&parent, &boot)],
            disks: vec![boot],
            point: Some(point.clone()),
            earlier_points: vec![],
            inspector_sizes: None,
            frozen: Some(frozen.clone()),
            closed: true,
            drop_boot_receipt: false,
            ledger_disks: None,
            token,
        };
        // A held worker answers a fresh challenge without accepting mutations.
        let nonce = proof::random()?;
        let ack = super::worker::call(
            &lab,
            &parent,
            &["confirm", &barrier, &proof::hex(&nonce)],
            vec![],
        )
        .await?;
        let mut expected = lab.trace[8]["details"]["ack"].clone();
        expected["digest"] = json!(proof::answer(
            secret,
            &nonce,
            u64::from(n) * (u64::from(n) + 1) / 2
        ));
        if ack != expected {
            return Err("worker no longer holds this checkpoint".into());
        }
        lab.record(
            "receipt",
            "capture",
            json!({"parent":parent,"point":point,"recovered":true,"inventory_reads":2}),
        )?;
        lab.record(
            "observed",
            "point_ready",
            json!({"point":point,"frozen_boot":frozen}),
        )?;
        let checkpoint =
            Checkpoint::release(&mut lab, &parent, &marker, barrier, point, frozen).await?;
        lab.closed = false;
        Ok((lab, parent, marker, checkpoint))
    }

    async fn capture_owned(&mut self, parent_id: &str, barrier: Option<&str>) -> R<()> {
        self.record("intent", "capture", json!({"parent":parent_id}))?;
        let machine = self.client.machine(parent_id);
        let mut request = machine
            .capture()
            .name(format!("tomo-origin-{}", self.earlier_points.len()))
            .label("tomo", "origin")
            .label("tomo-run", self.token.as_str());
        if let Some(id) = barrier {
            request = request.label("tomo-barrier", id);
        }
        let point = sdk("capture", request).await?;
        let id = point.id.to_string();
        if id.is_empty() || self.earlier_points.iter().any(|(point, _)| point == &id) {
            return Err("empty or reused Point ID".into());
        }
        self.point = Some(id.clone());
        self.record("receipt", "capture", json!({"point":id,"parent":parent_id}))?;
        let ready = sdk("point readiness", self.client.point(&point.id).ready()).await?;
        if ready.id != point.id
            || barrier.is_some_and(|id| {
                ready.labels.get("tomo-barrier").map(String::as_str) != Some(id)
                    || ready.labels.get("tomo-run") != Some(&self.token)
                    || ready.labels.get("tomo").map(String::as_str) != Some("origin")
            })
            || ready.of.as_str() != parent_id
            || ready.doubtful.is_some()
            || ready.disks.len() != 1
            || !matches!(ready.state, PointState::Ready)
        {
            return Err("Point failed identity, state or disk-count checks".into());
        }
        let boot = ready
            .disk("boot")
            .ok_or("Point missing boot disk")?
            .to_string();
        let disk = sdk("inspect frozen boot", self.client.disk(boot.as_str()).get()).await?;
        if !disk.frozen
            || disk.id.as_str() != boot
            || disk.doubtful.is_some()
            || boot.is_empty()
            || self.disks.contains(&boot)
            || self
                .earlier_points
                .iter()
                .any(|(_, frozen)| frozen == &boot)
        {
            return Err("invalid frozen boot disk".into());
        }
        self.record(
            "observed",
            "point_ready",
            json!({"point":id,"frozen_boot":boot}),
        )?;
        self.frozen = Some(boot);
        Ok(())
    }

    pub async fn child(&mut self, role: &str, restore: bool, worker_shell: &str) -> R<String> {
        if self.closed || self.frozen.is_none() || !valid_branch(role, restore) {
            return Err("child needs ready Point and valid role".into());
        }
        self.launch(&role.to_ascii_lowercase(), restore, worker_shell)
            .await
    }

    async fn submit_machine(
        &mut self,
        role: &str,
        restore: bool,
        worker_shell: &str,
        disk: &virtax::Disk,
    ) -> R<virtax::Machine> {
        let boot = disk.id.to_string();
        let name = format!("tomo-{role}");
        let action = if restore { "restore" } else { "boot" };
        self.record(
            "intent",
            action,
            json!({"role":role,"disk":boot,"point":self.point,"restore":restore}),
        )?;
        if restore {
            let point = self.point.as_deref().ok_or("no captured Point")?;
            sdk(
                action,
                self.client
                    .machines()
                    .create_from_point(point, &disk.id)
                    .name(&name)
                    .label("tomo", role)
                    .label("tomo-run", self.token.as_str()),
            )
            .await
        } else {
            sdk(
                action,
                self.client
                    .machines()
                    .create_oci(&disk.id, Size::new(1, Bytes::mib(512)))
                    .command(["/bin/sh"])
                    .args(["-ec", worker_shell])
                    .name(&name)
                    .label("tomo", role)
                    .label("tomo-run", self.token.as_str()),
            )
            .await
        }
    }

    async fn launch(&mut self, role: &str, restore: bool, worker_shell: &str) -> R<String> {
        self.launch_with_projection(role, restore, worker_shell, None)
            .await
    }

    async fn launch_with_projection(
        &mut self,
        role: &str,
        restore: bool,
        worker_shell: &str,
        running_sink: Option<File>,
    ) -> R<String> {
        let disk = self.prepare_disk(role).await?;
        self.launch_prepared(role, restore, worker_shell, running_sink, disk)
            .await
    }

    async fn launch_prepared(
        &mut self,
        role: &str,
        restore: bool,
        worker_shell: &str,
        running_sink: Option<File>,
        disk: virtax::Disk,
    ) -> R<String> {
        let boot = disk.id.to_string();
        let action = if restore { "restore" } else { "boot" };
        let machine = self
            .submit_machine(role, restore, worker_shell, &disk)
            .await?;
        if self.drop_boot_receipt && role == "parent" {
            // Test-only failure boundary. The SDK has returned, but the controller
            // has neither the provider ID nor a persisted machine receipt.
            drop(machine);
            std::fs::File::create_new("ready-for-kill")
                .map_err(|_| "marker failed")?
                .sync_all()
                .map_err(|_| "marker sync failed")?;
            tokio::time::sleep(Duration::from_secs(90)).await;
            return Err("missed lost receipt interruption".into());
        }
        let id = machine.id.to_string();
        if id.is_empty() || self.machines.iter().any(|m| m.id == id) {
            return Err("invalid machine receipt".into());
        }
        self.machines.push(OwnedMachine::new(&id, &boot));
        self.record(
            "receipt",
            action,
            json!({"role":role,"machine":id,"disk":boot}),
        )?;
        let live = sdk(
            "machine readiness",
            self.client.machine(&machine.id).until(Phase::Running),
        )
        .await?;
        if (matches!(
            role,
            "repo" | "repoleft" | "reporight" | "gradeleft" | "graderight"
        ) || COPY_ORDER.iter().any(|r| r.0 == role))
            && !single_boot_vm_matches(&live, role, &self.token)
        {
            return Err("grading VM identity or isolation mismatch".into());
        }
        if live.id != machine.id
            || !settled(&live)
            || live.phase != Phase::Running
            || live.shape.nets().next().is_some()
            || live.shape.blocks().count() != 1
            || !live
                .shape
                .blocks()
                .any(|b| b.is_boot() && b.disk == disk.id)
        {
            return Err("machine identity, boot or network mismatch".into());
        }
        if let Some(sink) = running_sink {
            // Only the drill supplies a sink. SQLite still commits the real
            // observation, then the projection fails and poisons this writer.
            self.journal = sink;
        }
        self.record(
            "observed",
            "running",
            json!({"role":role,"machine":id,"disk":boot,"nics":0}),
        )?;
        Ok(id)
    }

    pub async fn pair(&mut self) -> R<(String, String)> {
        let (left, right, a, b) = self.submit_pair(None).await?;
        let client = self.client.clone();
        let ha = client.machine(left.as_str());
        let hb = client.machine(right.as_str());
        let (ma, mb) = tokio::join!(
            sdk("ready A", ha.until(Phase::Running)),
            sdk("ready B", hb.until(Phase::Running))
        );
        for (role, id, disk, m) in [("a", &left, a, ma?), ("b", &right, b, mb?)] {
            if m.id.as_str() != id
                || !settled(&m)
                || m.phase != Phase::Running
                || m.shape.devices.len() != 1
                || !m
                    .shape
                    .blocks()
                    .any(|block| block.is_boot() && block.disk == disk.id)
            {
                return Err("restored machine mismatch".into());
            }
            self.record(
                "observed",
                "running",
                json!({"role":role,"machine":id,"disk":disk.id.to_string(),"nics":0}),
            )?;
        }
        Ok((left, right))
    }

    async fn prepare_pair(
        &mut self,
        reject: Option<&str>,
    ) -> R<(String, virtax::Disk, virtax::Disk)> {
        if self.closed || self.machines.len() != 1 || self.frozen.is_none() || self.disks.len() != 1
        {
            return Err("expected one parent and ready Point".into());
        }
        let point = self.point.clone().ok_or("missing Point")?;
        // Reserve each disk serially. Both restore intents must be durable
        // before either future may execute.
        let a = self.prepare_disk("a").await?;
        let b = self.prepare_disk("b").await?;
        for (role, disk) in [("a", &a), ("b", &b)] {
            let mut details =
                json!({"role":role,"disk":disk.id.to_string(),"point":point,"restore":true});
            if Some(role) == reject {
                details["name_bytes"] = json!(super::unsealed::NAME_BYTES);
            }
            self.record("intent", "restore", details)?;
        }
        Ok((point, a, b))
    }

    pub async fn reject_one(&mut self, role: &str) -> R<()> {
        let parent = self.parent("exec sleep 1800").await?;
        self.capture(&parent).await?;
        let (point, a, b) = self.prepare_pair(Some(role)).await?;
        let (good, bad, other) = if role == "a" {
            (&b, &a, "b")
        } else {
            (&a, &b, "a")
        };
        let accepted = restore(&self.client, &self.token, &point, good, other, false);
        let rejected = restore(&self.client, &self.token, &point, bad, role, true);
        // Observe both submissions. Only a typed name limit response proves
        // this rejection. A deadline or transport failure remains unknown.
        let (ok, err) = tokio::join!(
            sdk("sibling restore", accepted),
            timeout(Duration::from_secs(120), rejected.into_future())
        );
        let id = ok?.id.to_string();
        if id.is_empty() || id == parent {
            return Err("invalid sibling receipt".into());
        }
        self.record(
            "receipt",
            "restore",
            json!({"role":other,"disk":good.id.to_string(),"machine":id}),
        )?;
        if !matches!(
            err,
            Ok(Err(virtax::Error::Invalid(virtax::Invalid::OverLimit {
                what: virtax::Limited::Name,
                ..
            })))
        ) {
            return Err("expected typed name limit rejection, inspect inventory".into());
        }
        self.record(
            "receipt",
            "restore",
            json!({"role":role,"disk":bad.id.to_string(),"rejected":"name_over_limit"}),
        )
    }

    pub async fn resume_rejection(
        state: &super::pair_recovery::State,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        let native = super::native::Native::open(&state.token, Some(&receipts.text))?;
        if !native.settled() || native.restore_dispatches()? != 2 {
            return Err("unresolved sibling outcome".into());
        }
        let (client, _) = Self::session().await?;
        super::reject_inspect::inspect(&client, state).await?;
        let (other, disk, rejected) = if state.lost == "a" {
            ("b", &state.b, &state.a)
        } else {
            ("a", &state.a, &state.b)
        };
        let mut lab = Self {
            client,
            journal: receipts.into_journal()?,
            native,
            trace: Vec::new(),
            started: Instant::now(),
            machines: vec![
                OwnedMachine::new(&state.parent, &state.boot),
                OwnedMachine::new(&state.known, disk),
            ],
            disks: vec![state.boot.clone(), state.a.clone(), state.b.clone()],
            point: Some(state.point.clone()),
            earlier_points: vec![],
            inspector_sizes: None,
            frozen: Some(state.frozen.clone()),
            closed: false,
            drop_boot_receipt: false,
            ledger_disks: None,
            token: state.token.clone(),
        };
        lab.record(
            "observed",
            "running",
            json!({"role":other,"machine":state.known,"disk":disk,"nics":0}),
        )?;
        lab.record(
            "observed",
            "rejection_confirmed",
            json!({"role":state.lost,"disk":rejected,"reads":2}),
        )?;
        Ok(lab)
    }

    // The drill uses exactly the production pair dispatch path. Only the
    // selected receipt is suppressed. Both provider futures must succeed.
    async fn submit_pair(
        &mut self,
        omit: Option<&str>,
    ) -> R<(String, String, virtax::Disk, virtax::Disk)> {
        let (point, a, b) = self.prepare_pair(None).await?;
        let client = self.client.clone();
        let token = self.token.clone();
        let create = |role: &'static str, disk: virtax::Disk| {
            let command = restore(&client, &token, &point, &disk, role, false);
            async move { sdk("restore", command).await }
        };
        let mut fa = std::pin::pin!(create("a", a.clone()));
        let mut fb = std::pin::pin!(create("b", b.clone()));
        let mut accept =
            |role: &str, disk: &virtax::Disk, result: R<virtax::Machine>| -> R<String> {
                let id = result?.id.to_string();
                if id.is_empty()
                    || self.retired_identity(&id)
                    || self.disks.contains(&id)
                    || self.point.as_ref() == Some(&id)
                    || self.frozen.as_ref() == Some(&id)
                    || self.machines.iter().any(|m| m.id == id)
                {
                    return Err("ambiguous restore receipt".into());
                }
                if omit == Some(role) {
                    return Ok(id);
                }
                self.machines.push(OwnedMachine::new(&id, disk.id.as_str()));
                self.record(
                    "receipt",
                    "restore",
                    json!({"role":role,"disk":disk.id.to_string(),"machine":id}),
                )?;
                Ok(id)
            };
        // Drain the sibling even on failure so cleanup keeps every known ID.
        let (left, right) = tokio::select! {
            r=&mut fa => (accept("a",&a,r),accept("b",&b,fb.await)),
            r=&mut fb => {let right=accept("b",&b,r);(accept("a",&a,fa.await),right)}
        };
        let (left, right) = (left?, right?);
        if left == right {
            return Err("duplicate sibling identity".into());
        }
        Ok((left, right, a, b))
    }

    pub async fn interrupt_pair(&mut self, lost: &str) -> R<()> {
        let parent = self.parent("exec sleep 1800").await?;
        self.capture(&parent).await?;
        drop(self.submit_pair(Some(lost)).await?);
        if !self.native.pending_target("restore", lost) {
            return Err("expected unresolved sibling".into());
        }
        Ok(())
    }

    pub async fn resume_pair(
        state: &super::pair_recovery::State,
        guard: &super::pair_recovery::Guard,
        receipts: super::receipts::Receipts,
        guard_file: super::receipts::Receipts,
    ) -> R<Self> {
        super::pair_inspect::preflight(state, guard)?;
        let native = super::native::Native::open(&state.token, Some(&receipts.text))?;
        if !native.pending_target("restore", &state.lost) || native.restore_dispatches()? != 2 {
            return Err("unexpected pair ledger state".into());
        }
        let (client, _) = Self::session().await?;
        let missing = super::pair_inspect::inspect(&client, Some(state), guard)
            .await?
            .ok_or("missing sibling")?;
        drop(guard_file.into_journal()?);
        let (a, b, disk, known_disk) = if state.lost == "a" {
            (&missing, &state.known, &state.a, &state.b)
        } else {
            (&state.known, &missing, &state.b, &state.a)
        };
        let mut lab = Self {
            client,
            journal: receipts.into_journal()?,
            native,
            trace: Vec::new(),
            started: Instant::now(),
            machines: vec![
                OwnedMachine::new(&state.parent, &state.boot),
                OwnedMachine::new(&state.known, known_disk),
                OwnedMachine::new(&missing, disk),
            ],
            disks: vec![state.boot.clone(), state.a.clone(), state.b.clone()],
            point: Some(state.point.clone()),
            earlier_points: vec![],
            inspector_sizes: None,
            frozen: Some(state.frozen.clone()),
            closed: false,
            drop_boot_receipt: false,
            ledger_disks: None,
            token: state.token.clone(),
        };
        lab.record(
            "receipt",
            "restore",
            json!({"role":state.lost,"machine":missing,"disk":disk,"recovered":true}),
        )?;
        for (role, machine, boot) in [("a", a, &state.a), ("b", b, &state.b)] {
            lab.record(
                "observed",
                "running",
                json!({"role":role,"machine":machine,"disk":boot,"nics":0}),
            )?;
        }
        lab.record("observed", "protected_inventory", guard.details())?;
        Ok(lab)
    }

    pub async fn discover_parent(disk: &str, token: &str) -> R<String> {
        let (client, _) = Self::session().await?;
        super::lost::discover(&client, disk, token).await
    }

    async fn prepare_disk(&mut self, role: &str) -> R<virtax::Disk> {
        self.prepare_disk_from(role, self.frozen.clone()).await
    }

    async fn prepare_disk_from(&mut self, role: &str, source: Option<String>) -> R<virtax::Disk> {
        let name = format!("tomo-{role}");
        let action = if source.is_some() {
            "copy_disk"
        } else {
            "import_image"
        };
        self.record(
            "intent",
            action,
            json!({"role":role,"source":source.as_deref().unwrap_or(image(role))}),
        )?;
        #[cfg(feature = "disk-pool")]
        let pool_source = if source.is_none() {
            Some(super::disk_pool::source(&self.client, role).await?)
        } else {
            None
        };
        #[cfg(feature = "disk-pool")]
        let source = source.or_else(|| pool_source.clone());
        let disk = if let Some(ref source) = source {
            sdk(
                action,
                self.client
                    .disk(source.as_str())
                    .copy()
                    .name(&name)
                    .label("tomo", role)
                    .label("tomo-run", self.token.as_str()),
            )
            .await?
        } else {
            sdk(
                action,
                self.client
                    .disks()
                    .from_image(import_reference(role))
                    .name(&name)
                    .label("tomo", role)
                    .label("tomo-run", self.token.as_str()),
            )
            .await?
        };
        let boot = disk.id.to_string();
        if boot.is_empty()
            || self.retired_identity(&boot)
            || self.machines.iter().any(|m| m.id == boot)
            || self.point.as_ref() == Some(&boot)
            || self.earlier_points.iter().any(|(point, _)| point == &boot)
            || self.disks.contains(&boot)
            || self.frozen.as_ref() == Some(&boot)
            || self
                .earlier_points
                .iter()
                .any(|(_, frozen)| frozen == &boot)
            || source.as_ref() == Some(&boot)
            || disk.frozen
        {
            return Err("invalid writable disk receipt".into());
        }
        #[cfg(feature = "disk-pool")]
        {
            super::disk_pool::check_workload_disk(&boot)?;
            if let Some(id) = pool_source {
                super::disk_pool::record(role, &id, &boot)?;
            }
        }
        self.disks.push(boot.clone());
        self.record("receipt", action, json!({"role":role,"disk":boot}))?;
        let ready = sdk("disk readiness", self.client.disk(&disk.id).ready()).await?;
        if ready.id != disk.id
            || ready.frozen
            || ready.doubtful.is_some()
            || !matches!(ready.state, DiskState::Ready)
        {
            return Err("disk failed readiness checks".into());
        }
        self.record("observed", "disk_ready", json!({"role":role,"disk":boot}))?;
        Ok(ready)
    }

    /// Boot a fresh inspector with one unmounted writable copy of each
    /// captured boot disk. Only copies, never Point-owned disks, are removed.
    pub async fn inspector(&mut self) -> R<String> {
        self.launch_inspector(Inspector::First).await
    }

    pub async fn reinspect(&mut self) -> R<String> {
        self.launch_inspector(Inspector::Second).await
    }

    async fn confirm_first_inspector(&self) -> R<()> {
        let prior = self
            .machines
            .iter()
            .find(|m| matches!(m.attachments, Some((Inspector::First, _))))
            .ok_or("missing first inspector")?;
        let live = sdk(
            "verify first inspector",
            self.client.machine(prior.id.as_str()).get(),
        )
        .await?;
        if !prior.confirms(&live, &self.token) || !settled(&live) || live.phase != Phase::Running {
            return Err("first inspector no longer running with original disks".into());
        }
        Ok(())
    }

    async fn launch_inspector(&mut self, round: Inspector) -> R<String> {
        let (first, offset) = match self.earlier_points.as_slice() {
            [(_, first)] => (first, 0),
            [_, (_, first)] if self.has_proof_lineage() => (first, 4),
            [_, (_, first)] if self.repo_lineage() => (first, 3),
            _ => return Err("inspector requires two source Points".into()),
        };
        let second = self.frozen.clone().ok_or("missing second frozen disk")?;
        if self.closed
            || !self.native.settled()
            || self.point.is_none()
            || first == &second
            || !inspector_ready(
                round,
                &self.machines[offset..],
                &self.disks[offset..],
                self.trace.last(),
            )
            || self.inspector_sizes.is_some() != (round == Inspector::Second)
        {
            return Err("unexpected inspector lifecycle".into());
        }
        let first = first.clone();
        if round == Inspector::Second {
            self.confirm_first_inspector().await?;
        }
        let [role, left_role, right_role] = round.roles();
        let boot = self.prepare_disk_from(role, None).await?;
        let left = self.prepare_disk_from(left_role, Some(first)).await?;
        let right = self.prepare_disk_from(right_role, Some(second)).await?;
        let sizes = [checked_size(left.size)?, checked_size(right.size)?];
        if !round.accepts_sizes(self.inspector_sizes, sizes) {
            return Err("inspector copy sizes changed".into());
        }
        let mut details = json!({"role":role,"disk":boot.id.as_str(),
            "left":left.id.as_str(),"right":right.id.as_str()});
        let mut intent = details.clone();
        intent["point"] = Value::Null;
        intent["restore"] = json!(false);
        self.record("intent", "boot", intent)?;
        let machine = sdk(
            "boot inspector",
            self.client
                .machines()
                .create_oci(&boot.id, Size::new(1, Bytes::mib(512)))
                .command(["/bin/sh"])
                .args(["-ec", "exec sleep 1200"])
                .block(Block::new("left", &left.id))
                .block(Block::new("right", &right.id))
                .name(format!("tomo-{role}"))
                .label("tomo", role)
                .label("tomo-run", self.token.as_str()),
        )
        .await?;
        let id = machine.id.to_string();
        if id.is_empty()
            || self.retired_identity(&id)
            || self.machines.iter().any(|m| m.id == id)
            || self.disks.contains(&id)
            || self.point.as_ref() == Some(&id)
            || self.frozen.as_ref() == Some(&id)
            || self
                .earlier_points
                .iter()
                .any(|(p, d)| p == &id || d == &id)
        {
            return Err("invalid inspector machine receipt".into());
        }
        let owned = OwnedMachine {
            id: id.clone(),
            boot: boot.id.to_string(),
            seeded_role: None,
            attachments: Some((round, [left.id.to_string(), right.id.to_string()])),
        };
        self.machines.push(owned.clone());
        details["machine"] = json!(id);
        self.record("receipt", "boot", details.clone())?;
        let live = sdk(
            "inspector readiness",
            self.client.machine(&machine.id).until(Phase::Running),
        )
        .await?;
        if !owned.confirms(&live, &self.token) || !settled(&live) || live.phase != Phase::Running {
            return Err("inspector ownership or block mismatch".into());
        }
        details["nics"] = json!(0);
        self.record("observed", "running", details)?;
        if round == Inspector::Second {
            self.confirm_first_inspector().await?;
        }
        self.inspector_sizes = Some(sizes);
        Ok(id)
    }

    pub fn inspector_sizes(&self) -> R<[u64; 2]> {
        self.inspector_sizes
            .ok_or_else(|| "inspector not ready".into())
    }

    pub async fn interrupt_restore(&mut self, cut: &str) -> R<()> {
        let full = match cut {
            "full" => Some(
                OpenOptions::new()
                    .write(true)
                    .custom_flags(libc::O_NOFOLLOW)
                    .open("/dev/full")
                    .map_err(|_| "full device unavailable")?,
            ),
            "timeout" => None,
            #[cfg(feature = "fault-drills")]
            "sqlite" | "transport" => None,
            _ => return Err("invalid restore fault".into()),
        };
        let parent = self.parent("exec sleep 1800").await?;
        self.capture(&parent).await?;
        if let Some(device) = full {
            self.launch_with_projection("a", true, "", Some(device))
                .await?;
            return Err("projection unexpectedly succeeded".into());
        }
        let disk = self.prepare_disk("a").await?;
        #[cfg(feature = "fault-drills")]
        if cut == "sqlite" {
            let machine = self.submit_machine("a", true, "", &disk).await?;
            let id = machine.id.to_string();
            if id.is_empty() || id == parent {
                return Err("invalid restored machine".into());
            }
            self.native.force_restore_full()?;
            return self.record(
                "receipt",
                "restore",
                json!({"role":"a","machine":id,"disk":disk.id.to_string()}),
            );
        }
        #[cfg(feature = "fault-drills")]
        if cut == "transport" {
            let point = self.point.clone().ok_or("missing captured Point")?;
            let boot = disk.id.to_string();
            self.record(
                "intent",
                "restore",
                json!({"role":"a","disk":boot,"point":point,"restore":true}),
            )?;
            return super::transport_fault::disconnect(&self.token, point, boot).await;
        }
        withhold_reply(self.submit_machine("a", true, "", &disk)).await
    }

    pub async fn interrupt_at(&mut self, cut: &str) -> R<()> {
        if cut == "disk" {
            self.prepare_disk("parent").await?;
            return Ok(());
        }
        let parent = self.parent("exec sleep 1800").await?;
        self.capture(&parent).await?;
        match cut {
            "capture" => {}
            "lost_point_remove" => {
                let point = self.point.clone().ok_or("missing captured Point")?;
                self.submit_storage_removal(&point, true).await?;
            }
            "copy" => {
                self.prepare_disk("a").await?;
            }
            "lost_restore" => {
                // Deliberately discard the SDK result before recording an ID.
                // Recovery must observe the existing machine, never resubmit.
                let disk = self.prepare_disk("a").await?;
                drop(self.submit_machine("a", true, "", &disk).await?);
            }
            "running" | "removed" | "disk_removed" | "lost_machine_remove" | "lost_disk_remove" => {
                let child = self.child("A", true, "").await?;
                if cut == "disk_removed" {
                    self.retire_child(&child).await?;
                } else if cut != "running" {
                    let owned = self
                        .machines
                        .last()
                        .filter(|m| m.id == child)
                        .ok_or("missing child receipt")?
                        .clone();
                    if cut == "lost_machine_remove" {
                        return self.submit_machine_removal(&owned).await;
                    }
                    self.remove_machine(&owned).await?;
                    if cut == "lost_disk_remove" {
                        self.submit_storage_removal(&owned.boot, false).await?;
                        return Ok(());
                    }
                    self.machines.pop();
                }
            }
            _ => return Err("unsupported fork cut".into()),
        }
        Ok(())
    }

    pub async fn resume_fork(
        state: &super::fork::Checkpoint,
        token: &str,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        let native = super::native::Native::open(token, Some(&receipts.text))?;
        Self::resume_checked(state, token, receipts, native, Resume::Normal).await
    }

    pub async fn resume_resolved(token: &str, receipts: super::receipts::Receipts) -> R<Self> {
        let state = super::fork::parse_resolved(&receipts.text)?;
        let native = super::native::Native::open_resolved(token, &receipts.text)?;
        let mode = if receipts.text.lines().count() == 15 {
            Resume::ObserveChild
        } else {
            Resume::Normal
        };
        Self::resume_checked(&state, token, receipts, native, mode).await
    }

    pub async fn interrupt_receipt(
        state: &super::fork::Checkpoint,
        token: &str,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        let native = super::native::Native::open(token, Some(&receipts.text))?;
        Self::resume_checked(state, token, receipts, native, Resume::InterruptReceipt).await
    }

    pub async fn refuse_hidden(
        state: &super::fork::Checkpoint,
        token: &str,
        receipts: super::receipts::Receipts,
    ) -> R<Self> {
        let native = super::native::Native::open(token, Some(&receipts.text))?;
        if !native.pending_target("restore", "a") || native.restore_dispatches()? != 1 {
            return Err("unexpected native ledger state".into());
        }
        let (client, _) = Self::session().await?;
        super::fork_inspect::inspect_view(&client, token, state, true).await?;
        Err("visibility drill unexpectedly found a child".into())
    }

    pub async fn resume_full(token: &str, receipts: super::receipts::Receipts) -> R<Self> {
        let (native, line) = super::native::Native::open_full(token, &receipts.text)?;
        let raw = format!("{}{line}", receipts.text);
        let state = super::fork::parse(&raw, "running")?;
        Self::resume_checked(&state, token, receipts, native, Resume::Repair(line)).await
    }

    async fn resume_checked(
        state: &super::fork::Checkpoint,
        token: &str,
        receipts: super::receipts::Receipts,
        native: super::native::Native,
        mode: Resume,
    ) -> R<Self> {
        let matches_checkpoint = match (&state.lost_removal, state.lost_restore) {
            (Some(removal), false) => {
                let (action, id) = removal.target();
                native.pending_target(action, id)
            }
            (None, true) => native.pending_target("restore", "a"),
            (None, false) => native.settled(),
            _ => false,
        };
        if !matches_checkpoint {
            return Err("unexpected native ledger state".into());
        }
        let (client, _) = Self::session().await?;
        let child = super::fork_inspect::inspect(&client, token, state).await?;
        if !state.lost_restore && child != state.child {
            return Err("child identity changed during recovery".into());
        }
        let offset = receipts.text.len() as u64;
        let mut journal = receipts.into_journal()?;
        if let Resume::Repair(ref line) = mode {
            repair_projection(&mut journal, offset, line.as_bytes())?;
        }
        let mut lab = Self {
            client,
            journal,
            native,
            trace: Vec::new(),
            started: Instant::now(),
            machines: Vec::new(),
            disks: std::iter::once(state.boot.clone())
                .chain(state.copy.clone())
                .collect(),
            point: state.point.clone(),
            earlier_points: vec![],
            inspector_sizes: None,
            frozen: state.frozen.clone(),
            closed: false,
            drop_boot_receipt: false,
            ledger_disks: None,
            token: token.into(),
        };
        // Only the read-only inspection above may reconcile an unknown
        // delete. A missing target in both exact snapshots closes the original
        // operation. The target is never submitted for removal again.
        if let Some(removal) = &state.lost_removal {
            let (action, id) = removal.target();
            let field = if action == "remove_machine" {
                "machine"
            } else {
                "id"
            };
            lab.record(
                "receipt",
                action,
                json!({(field):id,"recovered":true,"absent_reads":2}),
            )?;
        }
        if let Some(parent) = &state.parent {
            lab.machines.push(OwnedMachine::new(parent, &state.boot));
        }
        if let Some(id) = child {
            let disk = state.copy.as_ref().ok_or("missing child disk")?;
            if state.lost_restore {
                lab.record(
                    "receipt",
                    "restore",
                    json!({"role":"a","machine":id,"disk":disk,"recovered":true}),
                )?;
                if matches!(mode, Resume::InterruptReceipt) {
                    return super::unsealed::kill();
                }
            }
            if state.lost_restore || matches!(mode, Resume::ObserveChild) {
                lab.record(
                    "observed",
                    "running",
                    json!({"role":"a","machine":id,"disk":disk,"nics":0}),
                )?;
            }
            lab.machines.push(OwnedMachine::new(&id, disk));
        }
        if !lab.native.settled() {
            return Err("unresolved fork operation".into());
        }
        Ok(lab)
    }

    async fn prefix_inventory(&self) -> R<Vec<virtax::Machine>> {
        tomo_inventory::require_runtime(&sdk("prefix version", self.client.version()).await?)?;
        let machines = sdk("prefix machines", self.client.machines().list()).await?;
        let disks = sdk("prefix disks", self.client.disks().list()).await?;
        let points = sdk("prefix points", self.client.points().list()).await?;
        if machines.len() != self.machines.len()
            || disks.len() != self.disks.len() + 1
            || points.len() != 1
            || !sdk("prefix networks", self.client.networks().list())
                .await?
                .is_empty()
        {
            return Err("unexpected prefix inventory".into());
        }
        let p = &points[0];
        if Some(p.id.as_str()) != self.point.as_deref()
            || p.of.as_str() != self.machines[0].id
            || p.labels.get("tomo-run") != Some(&self.token)
            || p.labels.get("tomo").map(String::as_str) != Some("origin")
            || !matches!(p.state, PointState::Ready)
            || p.doubtful.is_some()
            || p.disks.len() != 1
            || p.disk("boot").map(|id| id.as_str()) != self.frozen.as_deref()
            || !disks.iter().any(|d| {
                Some(d.id.as_str()) == self.frozen.as_deref()
                    && d.frozen
                    && d.doubtful.is_none()
                    && matches!(d.state, DiskState::Ready)
            })
        {
            return Err("prefix Point or frozen boot changed".into());
        }
        for (id, role) in self.disks.iter().zip(["repo", "a", "b"]) {
            let d = disks
                .iter()
                .find(|d| d.id.as_str() == id)
                .ok_or("missing prefix disk")?;
            check_owned_disk(d, role, &self.token)?;
            if let Some(owned) = self.machines.iter().find(|m| m.boot == *id) {
                let source = if role == "repo" {
                    None
                } else {
                    self.point.as_deref()
                };
                if !machines.iter().any(|m| {
                    owned.confirms(m, &self.token)
                        && m.name == format!("tomo-{role}")
                        && m.labels.get("tomo-run") == Some(&self.token)
                        && m.labels.get("tomo").map(String::as_str) == Some(role)
                        && m.from.as_ref().is_none_or(|id| Some(id.as_str()) == source)
                        && m.phase == Phase::Running
                        && m.wanted == Phase::Running
                        && m.on.is_some()
                        && m.moving.is_none()
                        && m.arriving.is_none()
                        && m.called_off.is_none()
                }) {
                    return Err("prefix machine binding changed".into());
                }
            }
        }
        Ok(machines)
    }

    // Compare private SDK records around each worker health sample. The caller
    // compares the two returned sets across the workload as well.
    pub(super) async fn prefix_placement(&self) -> R<Vec<virtax::Machine>> {
        use std::collections::BTreeSet;
        if self.machines.len() != 3
            || self.disks.len() != 3
            || self.machines.iter().any(|m| !self.disks.contains(&m.boot))
            || self
                .machines
                .iter()
                .map(|m| &m.boot)
                .collect::<BTreeSet<_>>()
                .len()
                != 3
        {
            return Err("expected three distinct owned boot disks".into());
        }
        let mut first = self.prefix_inventory().await?;
        let mut assigned = BTreeSet::new();
        let mut ids = BTreeSet::new();
        for m in &first {
            if !settled(m) || m.phase != Phase::Running || !ids.insert(m.id.as_str()) {
                return Err("unstable or duplicate placement".into());
            }
            assigned.insert(m.on.as_ref().ok_or("missing worker")?.to_string());
        }
        if assigned.len() != 1 {
            return Err("expected the dedicated single worker".into());
        }
        let nodes = sdk("placement workers", self.client.nodes()).await?;
        tomo_inventory::workers::verify(&nodes, &assigned)?;
        let mut second = self.prefix_inventory().await?;
        for group in [&mut first, &mut second] {
            group.sort_by(|a, b| a.id.as_str().cmp(b.id.as_str()));
        }
        if first != second {
            return Err("placement changed during worker check".into());
        }
        Ok(first)
    }

    pub(super) async fn retire_prefix_pair(&mut self, a: &str, b: &str) -> R<()> {
        if self.closed || !self.native.settled() || !self.earlier_points.is_empty() {
            return Err("unsettled prefix pair".into());
        }
        // Never retry a partial retirement through the ordinary cleanup path.
        self.closed = true;
        if !prefix_pair_ready(
            &self.trace,
            &self.machines,
            &self.disks,
            self.point.as_deref().ok_or("missing prefix Point")?,
            self.frozen.as_deref().ok_or("missing prefix disk")?,
            a,
            b,
        ) {
            return Err("unverified prefix pair".into());
        }
        self.prefix_inventory().await?;
        while self.machines.len() > 1 {
            let owned = self.machines.last().ok_or("missing child")?.clone();
            self.submit_removal(&owned, StopPolicy::RequireRunning)
                .await?;
            self.record("receipt", "remove_machine", json!({"machine":owned.id}))?;
            self.machines.pop();
        }
        self.prefix_inventory().await?;
        while self.disks.len() > 1 {
            let id = self.disks.last().ok_or("missing copy")?.clone();
            self.remove_storage(&id, false).await?;
            self.disks.pop();
        }
        self.prefix_inventory().await?;
        if !self.native.settled() {
            return Err("prefix retirement incomplete".into());
        }
        self.closed = false;
        Ok(())
    }

    // Serial submission trials retire a child early. Disarm automatic
    // cleanup while any removal is unresolved, including future cancellation.
    pub async fn retire_child(&mut self, id: &str) -> R<()> {
        if self.closed
            || !self.native.settled()
            || self.machines.len() != 2
            || self.disks.len() != 2
            || self.point.is_none()
            || !self.machines[1].matches(id, Some(&self.disks[1]))
        {
            return Err("expected exactly one owned child and its parent".into());
        }
        let disk = self.disks[1].clone();
        let child = sdk("verify serial child", self.client.machine(id).get()).await?;
        if child.id.as_str() != id
            || child.shape.blocks().count() != 1
            || !child
                .shape
                .blocks()
                .any(|b| b.is_boot() && b.disk.as_str() == disk)
        {
            return Err("serial child boot link changed".into());
        }
        self.closed = true;
        self.remove_machine(&self.machines[1].clone()).await?;
        self.machines.pop();
        self.remove_storage(&disk, false).await?;
        self.disks.pop();
        self.closed = false;
        Ok(())
    }

    async fn remove_machine(&mut self, owned: &OwnedMachine) -> R<()> {
        self.submit_machine_removal(owned).await?;
        self.record("receipt", "remove_machine", json!({"machine":owned.id}))
    }

    pub(super) async fn finish_stopped_cleanup(&mut self) -> R<()> {
        if self.closed || !self.native.settled() {
            return Err("unsettled stop".into());
        }
        let machine = self
            .machines
            .last()
            .cloned()
            .ok_or("missing stopped guest")?;
        self.closed = true;
        tomo_inventory::require_runtime(&sdk("pre-cleanup version", self.client.version()).await?)?;
        self.submit_removal(&machine, StopPolicy::AlreadyStopped)
            .await?;
        self.record("receipt", "remove_machine", json!({"machine":machine.id}))?;
        self.machines.pop();
        self.closed = false;
        self.cleanup().await
    }

    async fn submit_machine_removal(&mut self, owned: &OwnedMachine) -> R<()> {
        self.submit_removal(owned, StopPolicy::Normal).await
    }

    async fn submit_removal(&mut self, owned: &OwnedMachine, policy: StopPolicy) -> R<()> {
        let id = owned.id.as_str();
        let handle = self.client.machine(id);
        let now = sdk("inspect machine", handle.get()).await?;
        if !owned.confirms(&now, &self.token)
            || !settled(&now)
            || !owned.seeded_phase(now.phase, now.wanted, now.on.is_some(), Phase::Running)
        {
            return Err("machine identity or boot receipt changed".into());
        }
        let require_running = match policy {
            StopPolicy::RequireRunning => true,
            #[cfg(feature = "fault-drills")]
            StopPolicy::Disconnect | StopPolicy::DisconnectStop => true,
            _ => false,
        };
        if require_running
            && (now.phase != Phase::Running || now.wanted != Phase::Running || now.on.is_none())
        {
            return Err("removal target no longer running".into());
        }
        let require_stopped = match policy {
            StopPolicy::AlreadyStopped => true,
            #[cfg(feature = "fault-drills")]
            StopPolicy::DisconnectStoppedRemoval => true,
            _ => false,
        };
        if require_stopped
            && (now.phase != Phase::Stopped || now.wanted != Phase::Stopped || now.on.is_some())
        {
            return Err("confirmed stop changed before removal".into());
        }
        let stopped = if now.phase != Phase::Stopped {
            self.record("intent", "stop", json!({"machine":id}))?;
            // A journal commit can stall. A changed target leaves an unresolved
            // intent for reconciliation, even if the ID and boot disk match.
            if sdk("recheck stop target", handle.get()).await? != now {
                return Err("machine changed before stop".into());
            }
            #[cfg(feature = "fault-drills")]
            if matches!(policy, StopPolicy::DisconnectStop) {
                super::transport_fault::disconnect_stop(id).await?;
                // Stop returns a desired phase. Observe convergence without
                // acknowledging the command or sending another stop.
                for _ in 0..120 {
                    let m = sdk("observe stop", handle.get()).await?;
                    if !owned.confirms(&m, &self.token) || m.made != now.made {
                        return Err("stop identity changed".into());
                    }
                    if m.phase == Phase::Stopped && settled(&m) {
                        return Ok(());
                    }
                    tokio::time::sleep(Duration::from_millis(250)).await;
                }
                return Err("stop did not converge".into());
            }
            let arrival = sdk("stop", handle.stop().force().wait()).await?;
            let Arrival::Arrived(m) = arrival else {
                return Err("stop unconfirmed".into());
            };
            if !owned.confirms(&m, &self.token)
                || !settled(&m)
                || m.phase != Phase::Stopped
                || m.made != now.made
            {
                return Err("stop identity or placement changed".into());
            }
            if matches!(policy, StopPolicy::Drill(at) if self.trace.len() == at) {
                return super::unsealed::kill();
            }
            self.record("receipt", "stop", json!({"machine":id}))?;
            if matches!(policy, StopPolicy::Drill(at) if self.trace.len() == at) {
                return super::unsealed::kill();
            }
            m
        } else {
            if !require_stopped && !matches!(policy, StopPolicy::Normal) {
                return Err("drill guest stopped prematurely".into());
            }
            now
        };
        self.record("intent", "remove_machine", json!({"machine":id}))?;
        if sdk("recheck removal target", handle.get()).await? != stopped {
            return Err("stopped machine changed before removal".into());
        }
        #[cfg(feature = "fault-drills")]
        if matches!(
            policy,
            StopPolicy::Disconnect | StopPolicy::DisconnectStoppedRemoval
        ) {
            return super::transport_fault::disconnect_remove(id).await;
        }
        let receipt = sdk("remove machine", handle.remove()).await?;
        if receipt.removed.as_str() != id {
            return Err("removed machine ID mismatch".into());
        }
        Ok(())
    }

    async fn remove_storage(&mut self, id: &str, is_point: bool) -> R<()> {
        let action = self.submit_storage_removal(id, is_point).await?;
        self.record("receipt", action, json!({"id":id}))
    }

    async fn submit_storage_removal(&mut self, id: &str, is_point: bool) -> R<&'static str> {
        #[cfg(feature = "disk-pool")]
        super::disk_pool::check_workload_disk(id)?;
        // The resumed two-file cleanup retains its original launch order.
        // Recheck both disk identity and ownership just before each dispatch.
        if !is_point && let Some(disks) = &self.ledger_disks {
            let role = disks
                .iter()
                .position(|d| d == id)
                .and_then(|i| super::grade_inspect::LEDGER_ROLES.get(i))
                .ok_or("unknown ledger disk")?;
            let disk = sdk("inspect ledger disk", self.client.disk(id).get()).await?;
            if disk.id.as_str() != id {
                return Err("ledger disk identity changed".into());
            }
            check_owned_disk(&disk, role, &self.token)?;
        }
        let action = if is_point {
            "remove_point"
        } else {
            "remove_disk"
        };
        self.record("intent", action, json!({"id":id}))?;
        let removed = if is_point {
            sdk(action, self.client.point(id).remove())
                .await?
                .to_string()
        } else {
            sdk(action, self.client.disk(id).remove())
                .await?
                .to_string()
        };
        if removed != id {
            return Err(format!("{action} identity mismatch"));
        }
        Ok(action)
    }

    async fn remove_owned(&mut self, interrupt_after_child: bool) -> R<()> {
        if self.closed || !self.native.settled() {
            return Err("cleanup already attempted or native ledger unresolved".into());
        }
        let points = cleanup_points(
            &self.earlier_points,
            self.point.as_deref(),
            self.frozen.as_deref(),
        )?;
        tomo_inventory::require_runtime(&sdk("pre-cleanup version", self.client.version()).await?)?;
        self.closed = true;
        ordered_cleanup(
            self.machines.clone(),
            self.disks.clone(),
            points,
            async |item| match item {
                Removal::Machine(machine) => {
                    self.remove_machine(&machine).await?;
                    if interrupt_after_child {
                        return super::unsealed::kill();
                    }
                    Ok(())
                }
                Removal::Disk(id) => self.remove_storage(&id, false).await,
                Removal::Point(id) => self.remove_storage(&id, true).await,
            },
        )
        .await?;
        Ok(())
    }

    pub fn restore_dispatches(&self) -> R<usize> {
        self.native.restore_dispatches()
    }

    pub async fn cleanup_protected(&mut self, guard: &super::pair_recovery::Guard) -> R<()> {
        self.remove_owned(false).await?;
        super::pair_inspect::inspect(&self.client, None, guard).await?;
        self.record("observed", "final_protected_inventory", guard.details())
    }

    pub async fn interrupt_cleanup(&mut self) -> R<()> {
        if self.machines.len() != 2
            || self.disks.len() != 2
            || self.machines[1].boot != self.disks[1]
            || self.point.is_none()
        {
            return Err("expected one child before cleanup interruption".into());
        }
        self.remove_owned(true).await
    }

    pub async fn cleanup(&mut self) -> R<()> {
        self.remove_owned(false).await?;
        let rules = stable(&self.client).await?;
        self.record(
            "observed",
            "final_inventory",
            json!({"build":BUILD,"rules":rules,"empty_reads":2,"run_token":self.token}),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::{OwnedMachine, Removal, endpoint, ordered_cleanup, valid_branch};

    #[test]
    fn seeded_grader_requires_active_worker_before_stop_and_release_before_remove() {
        use virtax::Phase::{Running, Stopped};
        let mut machine = OwnedMachine::new("grader", "boot");
        machine.seeded_role = Some("gradeleft");
        for current in [Running, Stopped] {
            for wanted in [Running, Stopped] {
                for assigned in [true, false] {
                    assert_eq!(
                        machine.seeded_phase(current, wanted, assigned, Running),
                        current == Running && wanted == Running && assigned
                    );
                    assert_eq!(
                        machine.seeded_phase(current, wanted, assigned, Stopped),
                        current == Stopped && wanted == Stopped && !assigned
                    );
                }
            }
        }
    }

    #[test]
    fn unverified_capture_blocks_the_entire_cleanup_plan() {
        let prior = [("origin".to_owned(), "boot".to_owned())];
        for earlier in [&prior[..], &[]] {
            assert!(super::cleanup_points(earlier, Some("pending"), None).is_err());
            assert!(super::cleanup_points(earlier, None, Some("orphan")).is_err());
        }
        assert!(super::cleanup_points(&[], None, None).unwrap().is_empty());
        assert_eq!(
            super::cleanup_points(&prior, Some("child"), Some("copy")).unwrap(),
            ["origin", "child"]
        );
    }

    #[tokio::test]
    async fn response_deadline_requires_an_accepted_request() {
        let fault = super::withhold_reply(async { Ok("machine") });
        let result = tokio::time::timeout(std::time::Duration::from_secs(3), fault)
            .await
            .unwrap();
        assert_eq!(result.unwrap_err(), "restore response deadline expired");
        let rejected = super::withhold_reply(async { Err::<(), _>("rejected".into()) }).await;
        assert_eq!(rejected.unwrap_err(), "rejected");
    }

    #[test]
    fn repeated_prefix_requires_exact_receipts_in_either_order() {
        use serde_json::{Value, json};
        let disks = ["root".to_owned(), "left".to_owned(), "right".to_owned()];
        let mut machines = [
            OwnedMachine::new("parent", "root"),
            OwnedMachine::new("a1", "left"),
            OwnedMachine::new("b1", "right"),
        ];
        let ready = |trace: &[Value], owned: &[OwnedMachine]| {
            super::prefix_pair_ready(trace, owned, &disks, "point", "frozen", "a1", "b1")
        };
        let mut trace = vec![Value::Null; 27];
        trace[1] =
            json!({"action":"prefix_start","details":{"strategy":"repeat-restore","rows":100000}});
        trace[8] = json!({"action":"prefix_trial","details":{"machine":"parent","action":"prepare","sha256":"original"}});
        trace[11] =
            json!({"action":"point_ready","details":{"point":"point","frozen_boot":"frozen"}});
        for (i, (role, disk, id, action)) in [("a", "left", "a1", "A"), ("b", "right", "b1", "B")]
            .into_iter()
            .enumerate()
        {
            trace[12 + 3 * i] =
                json!({"action":"copy_disk","details":{"source":"frozen","role":role}});
            trace[13 + 3 * i] = json!({"details":{"disk":disk}});
            trace[18 + i] =
                json!({"action":"restore","details":{"role":role,"disk":disk,"point":"point"}});
            trace[20 + i] =
                json!({"stage":"receipt","action":"restore","details":{"machine":id,"disk":disk}});
            trace[24 + i] = json!({"stage":"observed","action":"prefix_trial","details":{"role":role,"machine":id,"action":action}});
        }
        trace[26] = json!({"stage":"observed","action":"prefix_trial","details":{"role":"repo","machine":"parent","action":"check","sha256":"original"}});
        assert!(ready(&trace, &machines));
        assert!(!ready(&trace[..26], &machines));
        for (strategy, rounds) in [
            ("repeat-restore", 3),
            ("repeat-six", 6),
            ("paired-restore", 1),
        ] {
            for round in 1..=6 {
                let mut history = trace[..12].to_vec();
                history[1]["details"]["strategy"] = json!(strategy);
                // Isolate the current retirement gate at each prior pair offset.
                history.resize(12 + 27 * (round - 1), Value::Null);
                history.extend_from_slice(&trace[12..]);
                assert_eq!(ready(&history, &machines), round < rounds);
                let mut stale = history.clone();
                stale[6] =
                    json!({"stage":"receipt","action":"remove_disk","details":{"id":"right"}});
                assert!(!ready(&stale, &machines));
                history.push(Value::Null);
                assert!(!ready(&history, &machines));
            }
        }
        machines.swap(1, 2);
        assert!(!ready(&trace, &machines));
        trace.swap(20, 21);
        assert!(ready(&trace, &machines));
        for (i, field) in [
            (1, "rows"),
            (11, "frozen_boot"),
            (12, "source"),
            (16, "disk"),
            (19, "point"),
            (20, "machine"),
            (24, "action"),
            (25, "role"),
            (26, "sha256"),
        ] {
            let mut bad = trace.clone();
            bad[i]["details"][field] = json!("changed");
            assert!(!ready(&bad, &machines));
        }
        for (action, key, id) in [
            ("remove_machine", "machine", "a1"),
            ("remove_disk", "id", "right"),
        ] {
            let mut bad = trace.clone();
            bad[6] = json!({"stage":"receipt","action":action,"details":{(key):id}});
            assert!(!ready(&bad, &machines));
        }
    }

    #[test]
    fn grading_copies_require_clean_template_and_completed_prior_trials() {
        use super::{COPY_ORDER, grade_copy_ready};
        use serde_json::json;
        let mut disks = vec![String::from("template")];
        let mut machines = Vec::new();
        let mut trace = vec![
            json!({"action":"inventory"}),
            json!({"action":"import_image","details":{"role":"gradetemplate","source":super::GRADE_IMAGE}}),
            json!({"action":"import_image","details":{"disk":"template"}}),
            json!({"action":"disk_ready","details":{"role":"gradetemplate","disk":"template"}}),
        ];
        for (index, (role, side, round)) in COPY_ORDER.into_iter().enumerate() {
            if index == 2 {
                assert_eq!(super::grade_progress(&machines, &disks, &trace), Some(2));
                assert!(!grade_copy_ready(role, &machines, &disks, &trace));
                let mut removals = Vec::new();
                for m in machines.iter().rev() {
                    for action in ["stop", "remove_machine"] {
                        removals.push((action, json!({"machine":m.id})));
                    }
                }
                for disk in disks[1..].iter().rev() {
                    removals.push(("remove_disk", json!({"id":disk})));
                }
                machines.clear();
                disks.truncate(1);
                for (action, details) in removals {
                    for stage in ["intent", "receipt"] {
                        assert!(!grade_copy_ready(role, &machines, &disks, &trace));
                        trace.push(json!({"stage":stage,"action":action,"details":details}));
                    }
                }
                for i in super::FIRST_PAIR..super::RETIRED_PAIR {
                    let mut bad = trace.clone();
                    bad[i]["details"] = json!({"id":"template"});
                    assert!(!grade_copy_ready(role, &machines, &disks, &bad));
                }
                let mut bad = trace.clone();
                bad.swap(27, 29);
                assert!(!grade_copy_ready(role, &machines, &disks, &bad));
                assert!(!grade_copy_ready(
                    role,
                    &machines,
                    &["template".into(), "stale".into()],
                    &trace
                ));
            }
            for (candidate, _, _) in COPY_ORDER {
                assert_eq!(
                    grade_copy_ready(candidate, &machines, &disks, &trace),
                    candidate == role
                );
            }
            let mut bad = trace.clone();
            bad[1]["details"]["source"] = json!(super::IMAGE);
            assert!(!grade_copy_ready(role, &machines, &disks, &bad));
            if !machines.is_empty() {
                for (key, value) in [
                    ("side", json!("other")),
                    ("round", json!(0)),
                    ("isolation", json!(false)),
                ] {
                    let mut bad = trace.clone();
                    bad.last_mut().unwrap()["details"][key] = value;
                    assert!(!grade_copy_ready(role, &machines, &disks, &bad));
                }
                let mut bad = trace.clone();
                let copy = trace.len() - 7;
                bad[copy]["details"]["source"] = json!(disks[1]);
                assert!(!grade_copy_ready(role, &machines, &disks, &bad));
                let mut reused = machines.clone();
                reused[0].boot.clone_from(&disks[0]);
                assert!(!grade_copy_ready(role, &reused, &disks, &trace));
            }
            let disk = format!("copy-{role}");
            machines.push(OwnedMachine::new(role, &disk));
            disks.push(disk.clone());
            trace.push(json!({"action":"copy_disk","details":{"role":role,"source":"template"}}));
            trace.extend(vec![serde_json::Value::Null; 4]);
            trace.push(json!({"stage":"observed","action":"running","details":{"machine":role,"disk":disk,"role":role}}));
            if let Some(next) = COPY_ORDER.get(index + 1) {
                assert!(!grade_copy_ready(next.0, &machines, &disks, &trace));
            }
            trace.push(json!({"stage":"observed","action":"grade_trial","details":{"side":side,"round":round,"isolation":true}}));
        }
        assert!(!grade_copy_ready("gradeleft1", &machines, &disks, &trace));
    }

    #[test]
    fn registry_transport_preserves_repository_and_digest() {
        for role in ["parent", "inspector", super::TEMPLATE] {
            let authority = if cfg!(feature = "local-registry") {
                "127.0.0.1:5199"
            } else {
                "docker.io"
            };
            assert_eq!(
                super::import_reference(role),
                format!(
                    "{authority}/{}",
                    super::image(role).strip_prefix("docker.io/").unwrap()
                )
            );
        }
    }

    #[test]
    fn grading_image_is_limited_to_the_fresh_import_roles() {
        for role in ["gradeleft", "graderight", "gradetemplate"] {
            assert_eq!(super::image(role), super::GRADE_IMAGE);
        }
        for role in [
            "parent",
            "inspector",
            "left",
            "right",
            "grade",
            "gradeleft2",
        ] {
            assert_eq!(super::image(role), super::IMAGE);
        }
    }

    #[test]
    fn a_siblings_owned_disk_is_not_the_expected_boot() {
        let a = OwnedMachine::new("machine-a", "disk-a");
        assert!(a.matches("machine-a", Some("disk-a")));
        assert!(!a.matches("machine-a", Some("disk-b")));
        assert!(!a.matches("machine-b", Some("disk-a")));
        assert!(!a.matches("machine-a", None));
    }

    #[test]
    fn inspector_requires_exact_unmounted_copies_and_no_other_devices() {
        use virtax::Block;
        let mut m = OwnedMachine::new("inspector", "boot-id");
        let boot = Block::new("boot", "boot-id");
        let left = Block::new("left", "left-id");
        let right = Block::new("right", "right-id");
        let valid = [&right, &boot, &left];
        assert!(m.confirms_blocks("inspector", 1, [&boot].into_iter()));
        assert!(!m.confirms_blocks("inspector", 3, valid.into_iter()));
        m.attachments = Some((
            super::Inspector::First,
            ["left-id".into(), "right-id".into()],
        ));
        assert!(m.confirms_blocks("inspector", 3, valid.into_iter()));
        assert!(!m.confirms_blocks("other", 3, valid.into_iter()));
        assert!(!m.confirms_blocks("inspector", 4, valid.into_iter()));
        assert!(!m.confirms_blocks("inspector", 3, [&boot, &left].into_iter()));
        for invalid in [
            left.clone(),
            Block::new("right", "left-id"),
            Block::new("other", "right-id"),
            right.clone().mount_at("/data"),
        ] {
            assert!(!m.confirms_blocks("inspector", 3, [&boot, &left, &invalid].into_iter()));
        }
        assert!(
            !m.confirms_blocks(
                "inspector",
                3,
                [
                    &boot,
                    &Block::new("right", "left-id"),
                    &Block::new("left", "right-id")
                ]
                .into_iter()
            )
        );
    }

    #[test]
    fn second_inspector_requires_first_file_check_and_original_disk_map() {
        use super::{
            Inspector::{First, Second},
            inspector_ready,
        };
        let mut machines = vec![OwnedMachine::new("parent", "boot")];
        let mut disks = vec!["boot".to_owned()];
        assert!(inspector_ready(First, &machines, &disks, None));
        let check =
            serde_json::json!({"stage":"observed","action":"file_check","details":{"round":1}});
        assert!(!inspector_ready(Second, &machines, &disks, Some(&check)));
        machines.push(OwnedMachine {
            id: "m1".into(),
            boot: "boot1".into(),
            seeded_role: None,
            attachments: Some((First, ["d1".into(), "d2".into()])),
        });
        disks.extend(["boot1".into(), "d1".into(), "d2".into()]);
        assert!(!inspector_ready(First, &machines, &disks, Some(&check)));
        assert!(!inspector_ready(Second, &machines, &disks, None));
        assert!(inspector_ready(Second, &machines, &disks, Some(&check)));
        let mut changed = check.clone();
        changed["details"]["round"] = serde_json::json!(2);
        assert!(!inspector_ready(Second, &machines, &disks, Some(&changed)));
        disks.swap(2, 3);
        assert!(!inspector_ready(Second, &machines, &disks, Some(&check)));
        disks.swap(2, 3);
        machines[1].attachments.as_mut().unwrap().0 = Second;
        assert!(!inspector_ready(Second, &machines, &disks, Some(&check)));
    }

    #[test]
    fn second_inspector_uses_distinct_roles_and_equal_ordered_sizes() {
        use super::Inspector::{First, Second};
        assert_eq!(First.roles(), ["inspector", "left", "right"]);
        assert_eq!(Second.roles(), ["inspector2", "left2", "right2"]);
        assert!(First.accepts_sizes(None, [4, 8]));
        assert!(!Second.accepts_sizes(None, [4, 8]));
        assert!(Second.accepts_sizes(Some([4, 8]), [4, 8]));
        assert!(!Second.accepts_sizes(Some([4, 8]), [8, 4]));
    }

    #[test]
    fn inspector_size_is_exact_in_bytes() {
        assert_eq!(
            super::checked_size(virtax::Bytes::mib(512)).unwrap(),
            536870912
        );
        assert!(super::checked_size(virtax::Bytes::new(0)).is_err());
        assert!(super::checked_size(virtax::Bytes::tib(u64::MAX)).is_err());
    }

    #[tokio::test]
    async fn cleanup_stops_at_first_uncertain_removal_in_any_phase() {
        let machines = vec![
            OwnedMachine::new("parent", "boot"),
            OwnedMachine::new("b", "db"),
            OwnedMachine::new("a", "da"),
        ];
        let disks = vec!["boot".to_string(), "da".into(), "db".into()];
        let expected = [
            Removal::Machine(OwnedMachine::new("a", "da")),
            Removal::Machine(OwnedMachine::new("b", "db")),
            Removal::Machine(OwnedMachine::new("parent", "boot")),
            Removal::Disk("db".into()),
            Removal::Disk("da".into()),
            Removal::Disk("boot".into()),
            Removal::Point("p".into()),
            Removal::Point("older".into()),
        ];
        for failure in 0..=expected.len() {
            let mut seen = Vec::new();
            let result = ordered_cleanup(
                machines.clone(),
                disks.clone(),
                vec!["older".into(), "p".into()],
                async |action| {
                    seen.push(action);
                    if seen.len() == failure + 1 {
                        Err("unconfirmed".into())
                    } else {
                        Ok(())
                    }
                },
            )
            .await;
            assert_eq!(result.is_ok(), failure == expected.len());
            assert_eq!(seen, expected[..(failure + 1).min(expected.len())]);
        }
    }

    #[test]
    fn cold_and_live_roles_cannot_be_interchanged() {
        for role in ["A", "B", "D"] {
            assert!(valid_branch(role, true));
            assert!(!valid_branch(role, false));
        }
        assert!(valid_branch("cold", false));
        assert!(!valid_branch("cold", true));
        assert!(!valid_branch("parent", true));
    }

    #[test]
    fn only_explicit_pinned_private_ipv4() {
        let pin = Some("10.1.2.3");
        assert_eq!(
            endpoint(pin, "http://10.1.2.3:7400").unwrap().to_string(),
            "10.1.2.3"
        );
        assert!(endpoint(None, "http://10.1.2.3:7400").is_err());
        assert!(endpoint(Some("192.0.2.1"), "http://192.0.2.1:7400").is_err());
        for url in [
            "http://10.1.2.4:7400",
            "http://10.1.2.3:7400/path",
            "http://10.1.2.3:7401",
            "10.1.2.3",
            "http://localhost:7400",
        ] {
            assert!(endpoint(pin, url).is_err());
        }
    }
}
