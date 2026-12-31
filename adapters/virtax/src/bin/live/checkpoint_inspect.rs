//! A lost capture receipt permits adoption of one existing Point only.
//! The caller retains the exclusive lab lock through discovery and binding.
use super::{
    Result,
    platform::{check_owned_disk, single_boot_vm_matches},
};
use std::{collections::BTreeMap, time::Duration};
use virtax::{Bytes, Client, Disk, DiskState, Machine, Point, PointState};

const CONFLICT: &str = "held checkpoint inventory conflict";

struct Held<'a> {
    token: &'a str,
    parent: &'a str,
    boot: &'a str,
    barrier: &'a str,
}

fn valid_id(id: &str) -> bool {
    (1..=128).contains(&id.len())
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

fn hex(id: &str, len: usize) -> bool {
    id.len() == len
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

impl Held<'_> {
    fn valid(&self) -> bool {
        hex(self.token, 32)
            && hex(self.barrier, 64)
            && valid_id(self.parent)
            && valid_id(self.boot)
            && self.parent != self.boot
    }

    fn owns_point(&self, source: &str, labels: &BTreeMap<String, String>) -> bool {
        source == self.parent
            && labels.len() == 3
            && labels.get("tomo").is_some_and(|s| s == "origin")
            && labels.get("tomo-run").is_some_and(|s| s == self.token)
            && labels
                .get("tomo-barrier")
                .is_some_and(|s| s == self.barrier)
    }

    fn storage(&self, point: &str, frozen: &str, disks: [(&str, Bytes); 2]) -> bool {
        let [(writable, size), (snapshot, copied)] = disks;
        valid_id(point)
            && valid_id(frozen)
            && ![self.parent, self.boot].contains(&point)
            && ![self.parent, self.boot, point].contains(&frozen)
            && writable == self.boot
            && snapshot == frozen
            && size.whole() > 0
            && copied == size
    }

    async fn read(&self, client: &Client) -> Result<(Machine, Point, Disk, Disk)> {
        tomo_inventory::require_runtime(&client.version().await.map_err(|_| CONFLICT)?)?;
        let machines = client.machines().list().await.map_err(|_| CONFLICT)?;
        let points = client.points().list().await.map_err(|_| CONFLICT)?;
        let disks = client.disks().list().await.map_err(|_| CONFLICT)?;
        #[cfg(feature = "disk-pool")]
        let disks = super::disk_pool::workload(disks, &machines)?;
        let networks = client.networks().list().await.map_err(|_| CONFLICT)?;
        let [vm] = machines.try_into().map_err(|_| CONFLICT)?;
        let [point] = points.try_into().map_err(|_| CONFLICT)?;
        let [mut boot, mut frozen] = disks.try_into().map_err(|_| CONFLICT)?;
        if !networks.is_empty()
            || !single_boot_vm_matches(&vm, "parent", self.token)
            || vm.id.as_str() != self.parent
            || vm.moving.is_some()
            || vm.arriving.is_some()
            || vm.called_off.is_some()
            || !vm
                .shape
                .blocks()
                .any(|b| b.is_boot() && b.disk.as_str() == self.boot)
        {
            return Err(CONFLICT.into());
        }

        // The Point's block name links the captured shape to the frozen
        // disk. The frozen object itself need not carry the source labels.
        if !self.owns_point(point.of.as_str(), &point.labels)
            || point.name != "tomo-origin-0"
            || !matches!(point.state, PointState::Ready)
            || point.doubtful.is_some()
            || point.disks.len() != 1
            || point.shape.cpus != vm.shape.cpus
            || point.shape.memory != vm.shape.memory
            || point.shape.kind != vm.shape.kind
            || point.shape.most != vm.shape.most
            || point.shape.devices.len() != 1
            || !point.shape.blocks().any(|b| b.is_boot())
        {
            return Err(CONFLICT.into());
        }
        let copy = point.disk("boot").ok_or(CONFLICT)?;
        if boot.frozen {
            std::mem::swap(&mut boot, &mut frozen);
        }
        check_owned_disk(&boot, "parent", self.token)?;
        if !frozen.frozen
            || frozen.doubtful.is_some()
            || !matches!(frozen.state, DiskState::Ready)
            || !self.storage(
                point.id.as_str(),
                copy.as_str(),
                [
                    (boot.id.as_str(), boot.size),
                    (frozen.id.as_str(), frozen.size),
                ],
            )
        {
            return Err(CONFLICT.into());
        }
        Ok((vm, point, boot, frozen))
    }
}

pub(super) async fn discover(
    client: &Client,
    token: &str,
    parent: &str,
    boot: &str,
    barrier: &str,
) -> Result<(String, String)> {
    let held = Held {
        token,
        parent,
        boot,
        barrier,
    };
    if !held.valid() {
        return Err("invalid held checkpoint identity".into());
    }
    tokio::time::timeout(Duration::from_secs(60), async {
        let first = held.read(client).await?;
        tokio::time::sleep(Duration::from_millis(250)).await;
        if held.read(client).await? != first {
            return Err("held checkpoint changed between inventory reads".into());
        }
        let (_, point, _, frozen) = first;
        Ok((point.id.to_string(), frozen.id.to_string()))
    })
    .await
    .map_err(|_| "checkpoint inventory deadline")?
}

#[cfg(test)]
mod tests {
    use super::*;

    fn held() -> Held<'static> {
        Held {
            token: "0123456789abcdef0123456789abcdef",
            parent: "vm-parent",
            boot: "disk-boot",
            barrier: "abababababababababababababababababababababababababababababababab",
        }
    }

    #[test]
    fn invalid_receipts_cannot_start_discovery() {
        let h = held();
        assert!(h.valid());
        for bad in [
            Held { token: "", ..h },
            Held {
                barrier: h.token,
                ..h
            },
            Held {
                boot: h.parent,
                ..h
            },
            Held {
                parent: "bad id",
                ..h
            },
            Held { boot: "", ..h },
        ] {
            assert!(!bad.valid());
        }
    }

    #[test]
    fn require_exact_capture_owner_and_generation_barrier() {
        let h = held();
        let labels = BTreeMap::from([
            ("tomo".into(), "origin".into()),
            ("tomo-run".into(), h.token.into()),
            ("tomo-barrier".into(), h.barrier.into()),
        ]);
        assert!(h.owns_point(h.parent, &labels));
        assert!(!h.owns_point("other-parent", &labels));
        for key in labels.keys() {
            let mut bad = labels.clone();
            bad.remove(key);
            assert!(!h.owns_point(h.parent, &bad));
            bad.insert(key.to_owned(), "stale".into());
            assert!(!h.owns_point(h.parent, &bad));
        }
        let mut extra = labels;
        extra.insert("other".into(), "tag".into());
        assert!(!h.owns_point(h.parent, &extra));
    }

    #[test]
    fn require_unique_frozen_copy_and_matching_size() {
        let h = held();
        let size = Bytes::mib(10);
        let pair = [(h.boot, size), ("copy", size)];
        assert!(h.storage("point", "copy", pair));
        for alias in ["", "bad id", h.boot, h.parent, "copy"] {
            assert!(!h.storage(alias, "copy", pair));
        }
        for alias in ["", "bad id", h.boot, h.parent, "point"] {
            assert!(!h.storage("point", alias, [pair[0], (alias, size)]));
        }
        for invalid in [
            [pair[0], pair[0]],
            [pair[1], pair[0]],
            [pair[0], ("other", size)],
            [pair[0], ("copy", Bytes::mib(9))],
            [(h.boot, Bytes::new(0)), ("copy", Bytes::new(0))],
        ] {
            assert!(!h.storage("point", "copy", invalid));
        }
    }
}
