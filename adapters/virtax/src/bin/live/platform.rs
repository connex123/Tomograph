//! One-shot lifecycle driver for an exclusive, empty, pinned private lab.
use serde_json::{Value, json};
use std::{
    env,
    fs::{File, OpenOptions},
    future::IntoFuture,
    io::Write,
    net::Ipv4Addr,
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    time::{Duration, Instant},
};
use tokio::time::timeout;
use virtax::{Api, ApiKey, Arrival, Bytes, Client, DiskState, Phase, PointState, Size};

pub const BUILD: &str = "d9ad17fef3331ffd";
// BusyBox 1.37, Linux amd64 OCI manifest. Verify with scripts/verify_image.py.
pub const IMAGE: &str = "docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a";
type R<T> = Result<T, String>;

pub struct Lab {
    pub client: Client,
    journal: File,
    started: Instant,
    machines: Vec<String>,
    disks: Vec<String>,
    point: Option<String>,
    frozen: Option<String>,
    closed: bool,
    pub token: String,
    pub drop_boot_receipt: bool,
}

fn endpoint(pin: Option<&str>, supplied: &str) -> R<Api> {
    let ip = pin
        .ok_or("live adapter built without TOMO_LAB_IPV4")?
        .parse::<Ipv4Addr>()
        .map_err(|_| "invalid private lab pin")?;
    if !ip.is_private() || supplied != format!("http://{ip}:7400") {
        return Err("explicit pinned private lab endpoint required".into());
    }
    // Api::Own takes an IP only and the 0.1.15 client supplies port 7400.
    ip.to_string()
        .parse()
        .map_err(|_| "invalid Virtax IP".into())
}

// One submission per mutation. Expiring this deadline does not cancel remote work.
async fn sdk<T>(action: &str, op: impl IntoFuture<Output = Result<T, virtax::Error>>) -> R<T> {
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
    if version.build != BUILD || !version.differing.is_empty() || version.raise.is_some() {
        return Err("unexpected, mixed or changing Virtax build".into());
    }
    let counts = [
        sdk("list machines", client.machines().list()).await?.len(),
        sdk("list disks", client.disks().list()).await?.len(),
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

    pub async fn resume(machine: &str, disk: &str, token: &str) -> R<Self> {
        let (client, _) = Self::session().await?;
        super::inspect::inspect(&client, machine, disk, token).await?;
        let journal = OpenOptions::new()
            .append(true)
            .open("lab.jsonl")
            .map_err(|_| "missing receipt log")?;
        Ok(Self {
            client,
            journal,
            started: Instant::now(),
            machines: vec![machine.into()],
            disks: vec![disk.into()],
            point: None,
            frozen: None,
            closed: false,
            drop_boot_receipt: false,
            token: token.into(),
        })
    }

    pub async fn connect() -> R<Self> {
        let (client, dir) = Self::session().await?;
        let rules = stable(&client).await?;
        let journal = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open("lab.jsonl")
            .map_err(|_| "cannot create a new lab.jsonl")?;
        dir.sync_all()
            .map_err(|_| "cannot sync working directory")?;
        let mut lab = Self {
            client,
            journal,
            started: Instant::now(),
            machines: vec![],
            disks: vec![],
            point: None,
            frozen: None,
            closed: false,
            drop_boot_receipt: false,
            token: "experiment".into(),
        };
        lab.record(
            "observed",
            "inventory",
            json!({"build":BUILD,"rules":rules,"empty_reads":2}),
        )?;
        Ok(lab)
    }

    fn record(&mut self, stage: &str, action: &str, details: Value) -> R<()> {
        let entry = json!({"elapsed_us":self.started.elapsed().as_micros(),"stage":stage,"action":action,"details":details});
        writeln!(self.journal, "{entry}")
            .and_then(|_| self.journal.sync_all())
            .map_err(|_| "lab journal write or sync failed".to_owned())
    }

    pub async fn parent(&mut self, worker_shell: &str) -> R<String> {
        if self.closed || !self.disks.is_empty() {
            return Err("parent already requested or lab closed".into());
        }
        self.launch("parent", false, worker_shell).await
    }

    pub async fn capture(&mut self, parent_id: &str) -> R<()> {
        if self.closed
            || self.point.is_some()
            || self.machines.first().map(String::as_str) != Some(parent_id)
        {
            return Err("capture requires the original parent exactly once".into());
        }
        self.record("intent", "capture", json!({"parent":parent_id}))?;
        let point = sdk(
            "capture",
            self.client
                .machine(parent_id)
                .capture()
                .name("tomo-origin")
                .label("tomo", "origin")
                .label("tomo-run", self.token.as_str()),
        )
        .await?;
        let id = point.id.to_string();
        if id.is_empty() {
            return Err("empty Point ID".into());
        }
        self.point = Some(id.clone());
        self.record("receipt", "capture", json!({"point":id,"parent":parent_id}))?;
        let ready = sdk("point readiness", self.client.point(&point.id).ready()).await?;
        if ready.id != point.id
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
            || self.disks.contains(&boot)
        {
            return Err("invalid frozen boot disk".into());
        }
        self.frozen = Some(boot.clone());
        self.record(
            "observed",
            "point_ready",
            json!({"point":id,"frozen_boot":boot}),
        )
    }

    pub async fn child(&mut self, role: &str, restore: bool, worker_shell: &str) -> R<String> {
        if self.closed || self.frozen.is_none() || !valid_branch(role, restore) {
            return Err("child needs ready Point and valid role".into());
        }
        self.launch(&role.to_ascii_lowercase(), restore, worker_shell)
            .await
    }

    async fn launch(&mut self, role: &str, restore: bool, worker_shell: &str) -> R<String> {
        let disk = self.prepare_disk(role).await?;
        let boot = disk.id.to_string();
        let name = format!("tomo-{role}");
        let action = if restore { "restore" } else { "boot" };
        self.record(
            "intent",
            action,
            json!({"role":role,"disk":boot,"point":self.point,"restore":restore}),
        )?;
        let machine = if restore {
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
            .await?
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
            .await?
        };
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
        if id.is_empty() || self.machines.contains(&id) {
            return Err("invalid machine receipt".into());
        }
        self.machines.push(id.clone());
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
        if live.id != machine.id
            || live.shape.nets().next().is_some()
            || live.shape.blocks().count() != 1
            || !live
                .shape
                .blocks()
                .any(|b| b.is_boot() && b.disk == disk.id)
        {
            return Err("machine identity, boot or network mismatch".into());
        }
        self.record(
            "observed",
            "running",
            json!({"role":role,"machine":id,"disk":boot,"nics":0}),
        )?;
        Ok(id)
    }

    pub async fn pair(&mut self) -> R<(String, String)> {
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
            self.record(
                "intent",
                "restore",
                json!({"role":role,"disk":disk.id.to_string(),"point":point,"restore":true}),
            )?;
        }
        let client = self.client.clone();
        let token = self.token.clone();
        let create = |role: &'static str, disk: virtax::Disk| {
            let command = client
                .machines()
                .create_from_point(point.as_str(), &disk.id)
                .name(format!("tomo-{role}"))
                .label("tomo", role)
                .label("tomo-run", token.as_str());
            async move { sdk("restore", command).await }
        };
        let mut fa = std::pin::pin!(create("a", a.clone()));
        let mut fb = std::pin::pin!(create("b", b.clone()));
        let mut accept =
            |role: &str, disk: &virtax::Disk, result: R<virtax::Machine>| -> R<String> {
                let id = result?.id.to_string();
                if id.is_empty() || self.machines.contains(&id) {
                    return Err("ambiguous restore receipt".into());
                }
                self.machines.push(id.clone());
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
        let ha = client.machine(left.as_str());
        let hb = client.machine(right.as_str());
        let (ma, mb) = tokio::join!(
            sdk("ready A", ha.until(Phase::Running)),
            sdk("ready B", hb.until(Phase::Running))
        );
        for (role, id, disk, m) in [("a", &left, a, ma?), ("b", &right, b, mb?)] {
            if m.id.as_str() != id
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

    pub async fn discover_parent(disk: &str, token: &str) -> R<String> {
        let (client, _) = Self::session().await?;
        super::lost::discover(&client, disk, token).await
    }

    async fn prepare_disk(&mut self, role: &str) -> R<virtax::Disk> {
        let name = format!("tomo-{role}");
        let source = self.frozen.clone();
        let action = if source.is_some() {
            "copy_disk"
        } else {
            "import_image"
        };
        self.record(
            "intent",
            action,
            json!({"role":role,"source":source.as_deref().unwrap_or(IMAGE)}),
        )?;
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
                    .from_image(IMAGE)
                    .name(&name)
                    .label("tomo", role)
                    .label("tomo-run", self.token.as_str()),
            )
            .await?
        };
        let boot = disk.id.to_string();
        if boot.is_empty()
            || self.disks.contains(&boot)
            || source.as_ref() == Some(&boot)
            || disk.frozen
        {
            return Err("invalid writable disk receipt".into());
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

    pub async fn interrupt_at(&mut self, cut: &str) -> R<()> {
        let parent = self.parent("exec sleep 1800").await?;
        self.capture(&parent).await?;
        if cut == "copy" {
            self.prepare_disk("a").await?;
        } else {
            let child = self.child("A", true, "").await?;
            if cut == "removed" {
                self.remove_machine(&child).await?;
                self.machines.pop();
            }
        }
        Ok(())
    }

    pub async fn resume_fork(state: &super::fork::Checkpoint, token: &str) -> R<Self> {
        let (client, _) = Self::session().await?;
        super::fork_inspect::inspect(
            &client,
            token,
            &state.parent,
            &state.boot,
            &state.point,
            &state.frozen,
            &state.copy,
            state.child.as_deref(),
        )
        .await?;
        let journal = OpenOptions::new()
            .append(true)
            .open("lab.jsonl")
            .map_err(|_| "receipt log unavailable")?;
        let mut machines = vec![state.parent.clone()];
        machines.extend(state.child.clone());
        Ok(Self {
            client,
            journal,
            started: Instant::now(),
            machines,
            disks: vec![state.boot.clone(), state.copy.clone()],
            point: Some(state.point.clone()),
            frozen: Some(state.frozen.clone()),
            closed: false,
            drop_boot_receipt: false,
            token: token.into(),
        })
    }

    // Only serial submission trials retire a child early. Disarm automatic
    // cleanup while any removal is unresolved, including future cancellation.
    pub async fn retire_child(&mut self, id: &str) -> R<()> {
        if self.closed
            || self.machines.len() != 2
            || self.disks.len() != 2
            || self.point.is_none()
            || self.machines[1] != id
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
        self.remove_machine(id).await?;
        self.machines.pop();
        self.remove_storage(&disk, false).await?;
        self.disks.pop();
        self.closed = false;
        Ok(())
    }

    async fn remove_machine(&mut self, id: &str) -> R<()> {
        let handle = self.client.machine(id);
        let now = sdk("inspect machine", handle.get()).await?;
        if now.id.as_str() != id
            || now.shape.blocks().count() != 1
            || !now
                .shape
                .blocks()
                .any(|b| b.is_boot() && self.disks.iter().any(|disk| b.disk.as_str() == disk))
        {
            return Err("machine identity changed".into());
        }
        if now.phase != Phase::Stopped || now.wanted != Phase::Stopped {
            self.record("intent", "stop", json!({"machine":id}))?;
            let arrival = sdk("stop", handle.stop().force().wait()).await?;
            if !matches!(arrival,Arrival::Arrived(ref m) if m.id.as_str()==id && m.phase==Phase::Stopped)
            {
                return Err("stop unconfirmed".into());
            }
            self.record("receipt", "stop", json!({"machine":id}))?;
        }
        self.record("intent", "remove_machine", json!({"machine":id}))?;
        let receipt = sdk("remove machine", handle.remove()).await?;
        if receipt.removed.as_str() != id {
            return Err("removed machine ID mismatch".into());
        }
        self.record("receipt", "remove_machine", json!({"machine":id}))
    }

    async fn remove_storage(&mut self, id: &str, is_point: bool) -> R<()> {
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
        self.record("receipt", action, json!({"id":id}))
    }

    pub async fn cleanup(&mut self) -> R<()> {
        if self.closed {
            return Err("cleanup already attempted".into());
        }
        self.closed = true;
        let mut failures = vec![];
        while let Some(id) = self.machines.pop() {
            if let Err(e) = self.remove_machine(&id).await {
                failures.push(e);
            }
        }
        while let Some(id) = self.disks.pop() {
            if let Err(e) = self.remove_storage(&id, false).await {
                failures.push(e);
            }
        }
        if let Some(id) = self.point.take()
            && let Err(e) = self.remove_storage(&id, true).await
        {
            failures.push(e);
        }
        match stable(&self.client).await {
            Ok(rules) => self.record(
                "observed",
                "final_inventory",
                json!({"build":BUILD,"rules":rules,"empty_reads":2}),
            )?,
            Err(e) => failures.push(e),
        }
        if failures.is_empty() {
            Ok(())
        } else {
            Err(failures.join(" | "))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{endpoint, valid_branch};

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
