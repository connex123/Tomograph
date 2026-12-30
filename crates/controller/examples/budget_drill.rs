//! Linux-only local demonstration. Never accepts a PID, command, or VM target.
#[path = "budget_drill/receipt.rs"]
mod receipt;
use serde_json::{Value, json};
use std::{
    env, fs,
    io::{Error, Result},
    os::fd::{AsRawFd, FromRawFd, OwnedFd},
    os::unix::process::CommandExt,
    process::{Child, Command},
    thread,
    time::{Duration, Instant},
};
use tomo_collector::{
    budget::{Breach, BudgetWindow, Limits},
    shadow::{Binding, Sample},
};

const EPOCH: u64 = 1;
const CPU_US: u64 = 80_000;
const DEADLINE_US: u64 = 250_000;

fn require(ok: bool, message: &str) -> Result<()> {
    if ok {
        Ok(())
    } else {
        Err(Error::other(message))
    }
}

// Keep both children unreaped until cleanup. The only pause operation targets
// the kernel handle acquired immediately after spawning the worker.
struct Worker {
    child: Child,
    handle: OwnedFd,
    binding: Binding,
    window: BudgetWindow,
    ticks_per_sec: u64,
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

struct Reading {
    start: u64,
    ticks: u64,
    stopped: bool,
}

fn read(pid: u32) -> Result<Reading> {
    let raw = fs::read_to_string(format!("/proc/{pid}/stat"))?;
    let (_, tail) = raw
        .rsplit_once(") ")
        .ok_or(Error::other("missing stat fields"))?;
    let fields: Vec<_> = tail.split_whitespace().collect();
    let number = |i: usize| {
        fields
            .get(i)
            .and_then(|s| s.parse::<u64>().ok())
            .ok_or(Error::other("invalid stat counter"))
    };
    require(
        matches!(fields.first(), Some(&"R" | &"S" | &"T")),
        "worker unavailable",
    )?;
    // The tail begins at field 3. Count only utime + stime, excluding descendants.
    Ok(Reading {
        start: number(19)?,
        ticks: number(11)?
            .checked_add(number(12)?)
            .ok_or(Error::other("counter overflow"))?,
        stopped: fields[0] == "T",
    })
}

impl Worker {
    fn spawn(slot: u64, limits: Limits) -> Result<Self> {
        let parent = std::process::id();
        let mut command = Command::new(env::current_exe()?);
        command.arg("--worker");
        // A stopped worker cannot reach its own timeout. Ask Linux to kill
        // it if the supervising thread dies, even during the pause.
        // SAFETY: only scalar system calls in the child, no allocation or locks.
        unsafe {
            command.pre_exec(move || {
                if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL, 0, 0, 0) != 0 {
                    return Err(Error::last_os_error());
                }
                if libc::getppid() as u32 != parent {
                    return Err(Error::from_raw_os_error(libc::ESRCH));
                }
                Ok(())
            });
        }
        let mut child = command.spawn()?;
        let pid = child.id();
        let setup = (|| {
            // SAFETY: pidfd_open takes a live child PID and zero flags.
            let fd = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) };
            if fd < 0 {
                return Err(Error::last_os_error());
            }
            // SAFETY: the successful syscall returns a new descriptor owned here.
            let handle = unsafe { OwnedFd::from_raw_fd(fd as i32) };
            // SAFETY: sysconf reads a constant system setting with no pointer arguments.
            let hz = unsafe { libc::sysconf(libc::_SC_CLK_TCK) };
            require(hz > 0, "invalid CPU tick rate")?;
            let binding = Binding {
                worker: 1,
                boot: 1,
                machine: slot,
                generation: 1,
                cgroup: 0,
                pid,
                pid_start_ticks: read(pid)?.start,
                membership_epoch: 1,
            };
            let window = BudgetWindow::new(EPOCH, binding, limits)
                .map_err(|_| Error::other("invalid limits"))?;
            Ok((handle, binding, window, hz as u64))
        })();
        match setup {
            Ok((handle, binding, window, ticks_per_sec)) => Ok(Self {
                child,
                handle,
                binding,
                window,
                ticks_per_sec,
            }),
            Err(err) => {
                let _ = child.kill();
                let _ = child.wait();
                Err(err)
            }
        }
    }

    fn reading(&self) -> Result<Reading> {
        let current = read(self.child.id())?;
        require(
            current.start == self.binding.pid_start_ticks,
            "worker changed",
        )?;
        Ok(current)
    }

    fn step(&mut self, clock: Instant, seq: u64, sample: bool) -> Result<Option<Breach>> {
        let reading = self.reading()?;
        require(!reading.stopped, "unexpected pause")?;
        let now = clock.elapsed().as_micros() as u64;
        if sample {
            let value = Sample {
                binding: self.binding,
                seq,
                monotonic_us: now,
                usage_us: reading.ticks * 1_000_000 / self.ticks_per_sec,
                // This counter belongs to one owned process. No cgroup is charged.
                exclusive: true,
                dropped: 0,
            };
            self.window
                .observe(EPOCH, value, now)
                .map_err(|_| Error::other("invalid interval"))?;
        }
        self.window
            .poll(EPOCH, self.binding, now)
            .map_err(|_| Error::other("invalid poll"))
    }

    fn signal(&self, signal: i32) -> Result<()> {
        // SAFETY: signal only this owned pidfd. Null siginfo asks for default delivery.
        let rc = unsafe {
            libc::syscall(
                libc::SYS_pidfd_send_signal,
                self.handle.as_raw_fd(),
                signal,
                std::ptr::null::<libc::siginfo_t>(),
                0,
            )
        };
        if rc != 0 {
            return Err(Error::last_os_error());
        }
        Ok(())
    }

    fn pause(&self) -> Result<()> {
        self.signal(libc::SIGSTOP)?;
        let start = Instant::now();
        while !self.reading()?.stopped {
            require(
                start.elapsed() < Duration::from_secs(2),
                "pause unconfirmed",
            )?;
            thread::sleep(Duration::from_millis(2));
        }
        Ok(())
    }
}

fn drill(target: usize, telemetry: bool) -> Result<Value> {
    let deadline_us = receipt::now()? + DEADLINE_US;
    let clock = Instant::now();
    let mut workers = Vec::new();
    for slot in 0..2 {
        let limited = slot == target;
        workers.push(Worker::spawn(
            slot as u64 + 1,
            Limits {
                cpu_us: if limited { CPU_US } else { 10_000_000 },
                started_us: 0,
                deadline_us: if limited && !telemetry {
                    DEADLINE_US
                } else {
                    8_000_000
                },
                max_interval_us: 1_000_000,
            },
        )?);
    }
    let sibling = 1 - target;
    let mut seq = 0;
    let breach = loop {
        seq += 1;
        require(
            workers[sibling].step(clock, seq, true)?.is_none(),
            "sibling breached",
        )?;
        if let Some(reason) = workers[target].step(clock, seq, telemetry)? {
            break reason;
        }
        require(clock.elapsed() < Duration::from_secs(7), "budget timeout")?;
        thread::sleep(Duration::from_millis(5));
    };
    let trigger = match (breach, telemetry) {
        (Breach::Cpu { .. }, true) => "cpu",
        (Breach::Deadline, false) => "deadline",
        _ => return Err(Error::other("unexpected trigger")),
    };
    let decision_us = clock.elapsed().as_micros() as u64;
    if telemetry {
        workers[target].pause()?;
    } else {
        receipt::exercise(&workers[target], deadline_us)?;
    }
    let confirmed_us = clock.elapsed().as_micros() as u64;
    let paused = workers[target].reading()?.ticks;
    let before = workers[sibling].reading()?.ticks;
    let start = Instant::now();
    let progress = loop {
        thread::sleep(Duration::from_millis(10));
        let state = workers[target].reading()?;
        require(state.stopped && state.ticks == paused, "target resumed")?;
        let now = clock.elapsed().as_micros() as u64;
        let worker = &mut workers[target];
        require(
            matches!(worker.window.poll(EPOCH, worker.binding, now), Ok(None)),
            "repeat breach",
        )?;
        seq += 1;
        require(
            workers[sibling].step(clock, seq, true)?.is_none(),
            "sibling breached",
        )?;
        let ticks = workers[sibling].reading()?.ticks.saturating_sub(before);
        if ticks >= 3 {
            break ticks;
        }
        require(
            start.elapsed() < Duration::from_secs(2),
            "no sibling progress",
        )?;
    };
    let final_state = workers[target].reading()?;
    require(
        final_state.stopped && final_state.ticks == paused,
        "pause lost",
    )?;
    let result = json!({"target": target, "trigger": trigger, "lost_reply_reconciled": !telemetry, "pause_confirmed": true,
        "decision_us":decision_us, "pause_confirmed_us":confirmed_us,
        "cpu_limit_us":CPU_US, "deadline_us":if telemetry {8_000_000} else {DEADLINE_US},
        "cpu_charged_us": telemetry.then(|| workers[target].window.charged_us()),
        "sibling_ticks_while_paused": progress, "ticks_per_second": workers[sibling].ticks_per_sec});
    for worker in &mut workers {
        worker.child.kill()?;
        worker.child.wait()?;
    }
    Ok(result)
}

fn main() -> Result<()> {
    match env::args().skip(1).collect::<Vec<_>>().as_slice() {
        [arg] if arg == "--worker" => {
            let start = Instant::now();
            while start.elapsed() < Duration::from_secs(12) {
                std::hint::spin_loop();
            }
        }
        [arg] if arg == "--containment" => receipt::containment::run()?,
        [arg] if arg == "--replacement" => receipt::replacement::run()?,
        [] => {
            let mut trials = Vec::new();
            for target in 0..2 {
                for telemetry in [true, false] {
                    trials.push(drill(target, telemetry)?);
                }
            }
            println!(
                "{}",
                json!({"scope":"owned Linux processes", "trials":trials})
            );
        }
        _ => return Err(Error::other("no external targets allowed")),
    }
    Ok(())
}
