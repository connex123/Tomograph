use std::{
    io::{self, Write},
    net::Shutdown,
    os::unix::net::UnixStream,
};
use tomo_guest::{MAX_BYTES, Method, Reply, Request, Session, Worker};

fn session(machine: &str, generation: u64, nonce: u8) -> Session {
    Session {
        machine: machine.into(),
        generation,
        nonce: [nonce; 32],
        policy_digest: [9; 32],
    }
}

fn request(s: &Session, method: Method, id: u64) -> Request {
    Request {
        method,
        id,
        session: s.clone(),
    }
}

fn send(worker: &mut Worker, bytes: &[u8]) -> io::Result<Reply> {
    let (mut client, server) = UnixStream::pair()?;
    client.write_all(bytes)?;
    client.shutdown(Shutdown::Write)?;
    worker.serve_one(server)?;
    Ok(serde_json::from_reader(client)?)
}

fn call(worker: &mut Worker, r: &Request) -> Reply {
    send(worker, &serde_json::to_vec(r).unwrap()).unwrap()
}

#[test]
fn inherited_state_is_fenced_before_child_bind() {
    let parent = session("parent", 1, 1);
    let child = session("child", 2, 2);
    let bind = request(&parent, Method::Bind, 1);
    let hello = request(&parent, Method::Hello, 2);
    let mut original = Worker::default();
    assert!(!call(&mut original, &bind).accepted);
    original.configure(parent.clone()).unwrap();
    assert!(!call(&mut original, &hello).accepted);
    assert!(call(&mut original, &bind).accepted);
    let mut fork = original.clone();
    // Even a missed hook cannot authorize the inherited result for the child lease.
    let stale = call(&mut fork, &hello);
    assert!(stale.accepted);
    assert!(!stale.matches_current(&hello, &child));
    fork.invalidate();
    assert!(!call(&mut fork, &bind).accepted);
    fork.configure(child.clone()).unwrap();
    assert!(!call(&mut fork, &bind).accepted);
    let hello_child = request(&child, Method::Hello, 3);
    assert!(!call(&mut fork, &hello_child).accepted);
    assert!(call(&mut fork, &request(&child, Method::Bind, 4)).accepted);
    assert!(!call(&mut fork, &hello).accepted);
    assert!(call(&mut fork, &hello_child).matches_current(&hello_child, &child));
    assert!(call(&mut original, &hello).matches_current(&hello, &parent));
}

#[test]
fn wake_rejects_nonce_reuse_stale_generation_and_late_reply() {
    let mut worker = Worker::default();
    let initial = session("guest", 1, 1);
    worker.configure(initial.clone()).unwrap();
    assert!(call(&mut worker, &request(&initial, Method::Bind, 1)).accepted);
    let pending = request(&initial, Method::Hello, 2);
    let late = call(&mut worker, &pending);
    assert!(!late.matches_current(&request(&initial, Method::Hello, 3), &initial));
    assert!(worker.configure(session("guest", 2, 1)).is_err());
    assert!(!call(&mut worker, &pending).accepted);
    assert!(worker.configure(session("guest", 1, 2)).is_err());
    let fresh = session("guest", 2, 2);
    worker.configure(fresh.clone()).unwrap();
    assert!(!late.matches_current(&pending, &fresh));
    let mut wrong = fresh.clone();
    wrong.policy_digest = [8; 32];
    assert!(!call(&mut worker, &request(&wrong, Method::Bind, 4)).accepted);
    assert!(call(&mut worker, &request(&fresh, Method::Bind, 4)).accepted);
    assert!(call(&mut worker, &request(&fresh, Method::Hello, 5)).accepted);
}

#[test]
fn invalid_frames_cannot_bind() {
    let mut worker = Worker::default();
    let lease = session("machine", 1, 1);
    worker.configure(lease.clone()).unwrap();
    let mut padded = serde_json::to_vec(&request(&lease, Method::Bind, 1)).unwrap();
    padded.resize(MAX_BYTES + 1, b' ');
    for bytes in [padded.as_slice(), b"{", b"{}", b"null", b""] {
        assert_eq!(
            send(&mut worker, bytes).unwrap_err().kind(),
            io::ErrorKind::InvalidData
        );
    }
    assert!(!call(&mut worker, &request(&lease, Method::Hello, 2)).accepted);
}
