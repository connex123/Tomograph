//! Serialized replacement for a provider that owns one logical machine.
//! All lifecycle writers must use this slot. A local mutex cannot protect
//! against a remote scheduler or make a machine-name-only RPC conditional.
use super::{
    Observation, Provider, ProviderError, ProviderResult, Target,
    containment::{Actuator, Snapshot},
};
use std::{
    io,
    sync::{Mutex, MutexGuard},
};

struct Entry<P> {
    target: Target,
    provider: P,
}

/// The provider must hold a stable incarnation handle. Never re-resolve a
/// mutable name inside the action. Do not re-enter the slot from a callback.
pub struct Slot<P>(Mutex<Entry<P>>);

impl<P> Slot<P> {
    /// The owner supplies a trusted binding and a generation that survives
    /// owner restarts. The slot itself is process-local.
    pub fn new(target: Target, provider: P) -> ProviderResult<Self> {
        target.validate()?;
        Ok(Self(Mutex::new(Entry { target, provider })))
    }

    fn current(&self, expected: &Target) -> ProviderResult<MutexGuard<'_, Entry<P>>> {
        let entry = self
            .0
            .lock()
            .map_err(|_| io::Error::other("provider slot poisoned"))?;
        if entry.target != *expected {
            return Err(ProviderError::IdentityChanged);
        }
        Ok(entry)
    }

    /// Publish a new handle only after every call on the old handle returns.
    /// The previous provider is returned for cleanup outside the lock.
    pub fn replace(&self, expected: &Target, next: Target, provider: P) -> ProviderResult<P> {
        next.validate()?;
        let mut entry = self.current(expected)?;
        if next.machine != expected.machine || next.generation <= expected.generation {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid successor").into());
        }
        Ok(std::mem::replace(
            &mut *entry,
            Entry {
                target: next,
                provider,
            },
        )
        .provider)
    }
}

// Hold the same guard from comparison through the provider effect. The inner
// provider checks the cutoff after lock acquisition, including time in queue.
impl<P: Provider> Provider for &Slot<P> {
    fn inspect(&mut self, target: &Target) -> ProviderResult<Observation> {
        self.current(target)?.provider.inspect(target)
    }

    fn pause(&mut self, target: &Target, until_us: Option<u64>) -> ProviderResult<()> {
        self.current(target)?.provider.pause(target, until_us)
    }
}

impl<P: Actuator> Actuator for &Slot<P> {
    fn capture(&mut self, target: &Target, until_us: u64) -> ProviderResult<Snapshot> {
        self.current(target)?.provider.capture(target, until_us)
    }

    fn stop(&mut self, target: &Target, until_us: u64) -> ProviderResult<()> {
        self.current(target)?.provider.stop(target, until_us)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn target(generation: u64) -> Target {
        Target {
            machine: "A".into(),
            worker: "w".into(),
            generation,
            host_boot: [1; 16],
        }
    }

    #[test]
    fn only_current_owner_can_advance_the_generation() {
        let slot = Slot::new(target(2), "original").unwrap();
        for bad in [
            target(1),
            target(2),
            Target {
                machine: "B".into(),
                ..target(3)
            },
            Target {
                worker: "".into(),
                ..target(3)
            },
            Target {
                host_boot: [0; 16],
                ..target(3)
            },
        ] {
            assert!(slot.replace(&target(2), bad, "invalid").is_err());
        }
        assert_eq!(
            slot.replace(&target(2), target(3), "next").unwrap(),
            "original"
        );
        assert!(matches!(
            slot.replace(&target(2), target(4), "stale writer"),
            Err(ProviderError::IdentityChanged)
        ));
        assert_eq!(slot.current(&target(3)).unwrap().provider, "next");
    }

    #[test]
    fn exclusive_through_effect_and_fail_closed_after_provider_panic() {
        use std::{
            sync::{TryLockError, mpsc},
            time::Duration,
        };
        struct Pausing(mpsc::Sender<()>, mpsc::Receiver<()>);
        impl Provider for Pausing {
            fn inspect(&mut self, _: &Target) -> ProviderResult<Observation> {
                unreachable!()
            }
            fn pause(&mut self, _: &Target, _: Option<u64>) -> ProviderResult<()> {
                self.0.send(()).unwrap();
                self.1.recv_timeout(Duration::from_secs(5)).unwrap();
                panic!("provider lost during action")
            }
        }
        let (entered, wait) = mpsc::channel();
        let (release, block) = mpsc::channel();
        let slot = Slot::new(target(1), Pausing(entered, block)).unwrap();
        std::thread::scope(|scope| {
            let writer = scope.spawn(|| (&slot).pause(&target(1), None));
            wait.recv_timeout(Duration::from_secs(5)).unwrap();
            assert!(matches!(slot.0.try_lock(), Err(TryLockError::WouldBlock)));
            release.send(()).unwrap();
            assert!(writer.join().is_err());
        });
        assert!(matches!(
            (&slot).inspect(&target(1)),
            Err(ProviderError::Io(_))
        ));
    }
}
