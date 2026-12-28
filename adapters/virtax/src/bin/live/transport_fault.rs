//! One generated Machine.Create, Machine.Capture, Machine.Stop, Machine.Remove or Disk.Remove call. Disconnect the pinned socket on the
//! first reply DATA frame without a listener or changes to host routing.
use super::{Result, platform};
use hyper_util::rt::TokioIo;
use std::{env, io, net::Ipv4Addr, time::Duration};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    net::TcpStream,
    time::timeout,
};
use tonic::transport::Endpoint;
use virtax_control_api::{
    disk::{self, disk_client::DiskClient},
    machine::{
        CaptureRequest, CreateRequest, RemoveRequest, StopRequest, machine_client::MachineClient,
    },
    proof::Proof,
};
use virtax_machine::proto::{Described, FromPoint, Labels, Start, start};

const INVALID: &str = "connection did not reach response data";

enum Request {
    Create(Box<CreateRequest>),
    Capture(CaptureRequest),
    Stop(StopRequest),
    Remove(RemoveRequest),
    RemoveDisk(disk::RemoveRequest),
}

impl Request {
    fn action(&self) -> &'static str {
        match self {
            Self::Create(_) => "restore",
            Self::Capture(_) => "capture",
            Self::Stop(_) => "stop",
            Self::Remove(_) | Self::RemoveDisk(_) => "remove",
        }
    }
}

// Forward HTTP/2 connection control only. Require HEADERS followed by a
// nonempty DATA frame on stream 1. Never forward application responses.
async fn response(
    mut from: impl AsyncRead + Unpin,
    mut to: impl AsyncWrite + Unpin,
) -> io::Result<()> {
    let mut headers = false;
    for _ in 0..64 {
        let mut h = [0; 9];
        from.read_exact(&mut h).await?;
        let n = u32::from_be_bytes([0, h[0], h[1], h[2]]) as usize;
        let stream = u32::from_be_bytes([h[5], h[6], h[7], h[8]]);
        if n > 16384 {
            break;
        }
        match (stream, h[3]) {
            (0, 4 | 6 | 8) => {
                let mut control = vec![0; n];
                from.read_exact(&mut control).await?;
                to.write_all(&h).await?;
                to.write_all(&control).await?;
            }
            (1, 1) if !headers && h[4] == 4 && n > 0 => {
                headers = true;
                from.read_exact(&mut vec![0; n]).await?;
            }
            (1, 0) if headers && n > 0 && h[4] & 8 == 0 => {
                from.read_u8().await?;
                return Ok(());
            }
            (1, 8) if n == 4 => {
                from.read_u32().await?;
            }
            _ => break,
        }
    }
    Err(io::Error::new(io::ErrorKind::InvalidData, INVALID))
}

pub async fn disconnect(token: &str, point: String, disk: String) -> Result<()> {
    let request = CreateRequest {
        start: Some(Start {
            from: Some(start::From::Point(FromPoint { point, disk })),
        }),
        described: Some(Described {
            name: Some("tomo-a".into()),
            labels: Some(Labels {
                labels: [
                    ("tomo".into(), "a".into()),
                    ("tomo-run".into(), token.into()),
                ]
                .into(),
            }),
            tags: None,
        }),
        ..Default::default()
    };
    pinned(Request::Create(Box::new(request))).await
}

/// Only the caller can verify ownership and later reconcile an absent VM.
/// Success means the client lost a response, never that removal succeeded.
fn validate_target(id: &str) -> Result<()> {
    if id.is_empty() || id.len() > 256 || !id.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("invalid removal target".into());
    }
    Ok(())
}

fn capture(parent: &str, token: &str, barrier: &str) -> Request {
    Request::Capture(CaptureRequest {
        machine: parent.into(),
        described: Some(Described {
            name: Some("tomo-origin-0".into()),
            labels: Some(Labels {
                labels: [
                    ("tomo".into(), "origin".into()),
                    ("tomo-run".into(), token.into()),
                    ("tomo-barrier".into(), barrier.into()),
                ]
                .into(),
            }),
            tags: None,
        }),
    })
}

pub(super) async fn disconnect_capture(parent: &str, token: &str, barrier: &str) -> Result<()> {
    validate_target(parent)?;
    pinned(capture(parent, token, barrier)).await
}

fn force_stop(id: &str) -> Request {
    Request::Stop(StopRequest {
        machine: id.into(),
        force: Some(true),
        grace: None,
    })
}

pub(super) async fn disconnect_stop(id: &str) -> Result<()> {
    validate_target(id)?;
    pinned(force_stop(id)).await
}

pub(super) async fn disconnect_remove_disk(id: &str) -> Result<()> {
    validate_target(id)?;
    pinned(Request::RemoveDisk(disk::RemoveRequest { disk: id.into() })).await
}

pub(super) async fn disconnect_remove(id: &str) -> Result<()> {
    validate_target(id)?;
    pinned(Request::Remove(RemoveRequest { machine: id.into() })).await
}

async fn pinned(request: Request) -> Result<()> {
    let action = request.action();
    let supplied = env::var("VIRTAX_API").map_err(|_| "missing endpoint")?;
    let pin = option_env!("TOMO_LAB_IPV4");
    platform::endpoint(pin, &supplied)?;
    let ip: Ipv4Addr = pin
        .ok_or("missing pin")?
        .parse()
        .map_err(|_| "invalid pin")?;
    let secret = env::var("VIRTAX_API_KEY").map_err(|_| "missing key")?;
    let proof = Proof::new(&secret).map_err(|_| "invalid key")?;
    let endpoint = Endpoint::from_shared(supplied).map_err(|_| "invalid endpoint")?;
    timeout(Duration::from_secs(120), async {
        let socket = TcpStream::connect((ip, 7400))
            .await
            .map_err(|_| format!("{action} connect failed"))?;
        call(socket, endpoint, proof, request).await
    })
    .await
    .map_err(|_| format!("{action} transport deadline, inspect inventory"))?
}

async fn call(
    socket: impl AsyncRead + AsyncWrite + Unpin,
    endpoint: Endpoint,
    proof: Proof,
    request: Request,
) -> Result<()> {
    let (mut read, mut write) = tokio::io::split(socket);
    let (client, pipe) = tokio::io::duplex(65536);
    let (mut outbound, inbound) = tokio::io::split(pipe);
    let mut single = Some(TokioIo::new(client));
    let connector = tower::service_fn(move |_| {
        std::future::ready(
            single
                .take()
                .ok_or(io::Error::from(io::ErrorKind::NotConnected)),
        )
    });
    let action = request.action();
    let lifecycle_change = !matches!(request, Request::Create(_));
    let rpc = async {
        let channel = endpoint
            .connect_with_connector(connector)
            .await
            .map_err(|_| format!("{action} handshake failed"))?;

        match request {
            Request::Create(req) => MachineClient::with_interceptor(channel, proof)
                .create(*req)
                .await
                .err(),
            Request::Capture(req) => MachineClient::with_interceptor(channel, proof)
                .capture(req)
                .await
                .err(),
            Request::Stop(req) => MachineClient::with_interceptor(channel, proof)
                .stop(req)
                .await
                .err(),
            Request::Remove(req) => MachineClient::with_interceptor(channel, proof)
                .remove(req)
                .await
                .err(),
            Request::RemoveDisk(req) => DiskClient::with_interceptor(channel, proof)
                .remove(req)
                .await
                .err(),
        }
        .ok_or_else(|| format!("{action} reply unexpectedly delivered"))
    };
    let link = async move {
        tokio::select! {
            _=tokio::io::copy(&mut outbound,&mut write)=>Err(INVALID),
            result=response(&mut read,inbound)=>result.map_err(|_|INVALID),
        }
    };
    let (status, cut) = tokio::join!(rpc, link);
    cut?;
    let status = status?;
    if !matches!(
        status.code(),
        tonic::Code::Unavailable | tonic::Code::Unknown | tonic::Code::Internal
    ) {
        return Err("unexpected disconnect status".to_string());
    }
    if lifecycle_change {
        Ok(())
    } else {
        Err("restore response transport disconnected".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const SETTINGS: &[u8] = &[0, 0, 0, 4, 0, 0, 0, 0, 0];
    const HEADERS: &[u8] = &[0, 0, 1, 1, 4, 0, 0, 0, 1, 136];
    const DATA: &[u8] = &[0, 0, 5, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0];

    #[tokio::test]
    async fn require_response_body_and_do_not_leak_it() {
        let mut output = Vec::new();
        response([SETTINGS, HEADERS, DATA].concat().as_slice(), &mut output)
            .await
            .unwrap();
        assert_eq!(output, SETTINGS);
        for invalid in [
            DATA.to_vec(),
            HEADERS.to_vec(),
            [HEADERS, &DATA[..9]].concat(),
            [HEADERS, HEADERS, DATA].concat(),
            [HEADERS, &[0, 0, 1, 0, 0, 0, 0, 0, 3, 0]].concat(),
        ] {
            assert!(
                response(invalid.as_slice(), tokio::io::sink())
                    .await
                    .is_err()
            );
        }
    }

    async fn simulate_call(request: Request, reply: &[u8]) -> Result<()> {
        let expected: Option<&[u8]> = match request {
            Request::Stop(_) => Some(b"\0\0\0\0\x09\x0a\x05vm-42\x10\x01"),
            Request::Create(_) | Request::Capture(_) => None,
            Request::Remove(_) => Some(b"\0\0\0\0\x07\x0a\x05vm-42"),
            Request::RemoveDisk(_) => Some(b"\0\0\0\0\x07\x0a\x05right"),
        };
        let (client, mut server) = tokio::io::duplex(65536);
        let simulate = async {
            let mut preface = [0; 24];
            server.read_exact(&mut preface).await.unwrap();
            assert_eq!(&preface, b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n");
            server.write_all(SETTINGS).await.unwrap();
            let mut body = Vec::new();
            loop {
                let mut header = [0; 9];
                server.read_exact(&mut header).await.unwrap();
                let n = u32::from_be_bytes([0, header[0], header[1], header[2]]) as usize;
                let mut frame = vec![0; n];
                server.read_exact(&mut frame).await.unwrap();
                if header[3] == 0 {
                    assert_eq!(&header[5..], &[0, 0, 0, 1]);
                    body.extend(frame);
                    if header[4] & 1 != 0 {
                        break;
                    }
                }
            }
            if let Some(bytes) = expected {
                assert_eq!(body, bytes);
            }
            server.write_all(reply).await.unwrap();
            server.shutdown().await.unwrap();
        };
        let rpc = call(
            client,
            Endpoint::from_static("http://localhost"),
            Proof::new("test").unwrap(),
            request,
        );
        let (status, ()) = timeout(Duration::from_secs(3), async {
            tokio::join!(rpc, simulate)
        })
        .await
        .unwrap();
        status
    }

    #[tokio::test]
    async fn generated_client_loses_response_after_single_request() {
        let request = Request::Create(Box::default());
        let status = simulate_call(request, &[HEADERS, DATA].concat()).await;
        assert_eq!(
            status.unwrap_err(),
            "restore response transport disconnected"
        );
    }

    #[tokio::test]
    async fn capture_drops_a_response_with_ownership_labels() {
        let build = || capture("vm-42", "token", "barrier");
        let Request::Capture(req) = build() else {
            unreachable!()
        };
        let description = req.described.unwrap();
        assert_eq!(description.name.as_deref(), Some("tomo-origin-0"));
        let labels = description.labels.unwrap().labels;
        assert_eq!(labels["tomo-run"], "token");
        assert_eq!(labels["tomo-barrier"], "barrier");
        simulate_call(build(), &[HEADERS, DATA].concat())
            .await
            .unwrap();
        assert!(simulate_call(build(), HEADERS).await.is_err());
    }

    #[tokio::test]
    async fn stop_drops_only_a_response_after_one_force_request() {
        simulate_call(force_stop("vm-42"), &[HEADERS, DATA].concat())
            .await
            .unwrap();
        assert!(simulate_call(force_stop("vm-42"), HEADERS).await.is_err());
    }

    #[tokio::test]
    async fn removal_requires_response_data_for_the_single_request() {
        let disk = || {
            Request::RemoveDisk(disk::RemoveRequest {
                disk: "right".into(),
            })
        };
        simulate_call(disk(), &[HEADERS, DATA].concat())
            .await
            .unwrap();
        assert!(simulate_call(disk(), HEADERS).await.is_err());
        let request = || {
            Request::Remove(RemoveRequest {
                machine: "vm-42".into(),
            })
        };
        simulate_call(request(), &[HEADERS, DATA].concat())
            .await
            .unwrap();
        for invalid in [vec![], HEADERS.to_vec(), [HEADERS, &DATA[..9]].concat()] {
            assert!(simulate_call(request(), &invalid).await.is_err());
        }
    }

    #[tokio::test]
    async fn malformed_targets_are_rejected_before_connecting() {
        for id in ["", "vm id", "vm\n", &"x".repeat(257)] {
            assert_eq!(
                disconnect_stop(id).await.unwrap_err(),
                "invalid removal target"
            );
            assert_eq!(
                disconnect_remove_disk(id).await.unwrap_err(),
                "invalid removal target"
            );
            assert_eq!(
                disconnect_remove(id).await.unwrap_err(),
                "invalid removal target"
            );
        }
    }
}
