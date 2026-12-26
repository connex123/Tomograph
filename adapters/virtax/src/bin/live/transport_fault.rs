//! One generated Machine.Create call. Disconnect the pinned socket on the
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
    machine::{CreateRequest, machine_client::MachineClient},
    proof::Proof,
};
use virtax_machine::proto::{Described, FromPoint, Labels, Start, start};

const INVALID: &str = "restore connection did not reach response data";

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
    let supplied = env::var("VIRTAX_API").map_err(|_| "missing endpoint")?;
    let pin = option_env!("TOMO_LAB_IPV4");
    platform::endpoint(pin, &supplied)?;
    let ip: Ipv4Addr = pin
        .ok_or("missing pin")?
        .parse()
        .map_err(|_| "invalid pin")?;
    let secret = env::var("VIRTAX_API_KEY").map_err(|_| "missing key")?;
    let proof = Proof::new(&secret).map_err(|_| "invalid key")?;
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
    let endpoint = Endpoint::from_shared(supplied).map_err(|_| "invalid endpoint")?;
    timeout(Duration::from_secs(120), async {
        let socket = TcpStream::connect((ip, 7400))
            .await
            .map_err(|_| "restore connect failed")?;
        call(socket, endpoint, proof, request).await
    })
    .await
    .map_err(|_| "restore transport deadline, inspect inventory")?
}

async fn call(
    socket: impl AsyncRead + AsyncWrite + Unpin,
    endpoint: Endpoint,
    proof: Proof,
    request: CreateRequest,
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
    let rpc = async {
        let channel = endpoint
            .connect_with_connector(connector)
            .await
            .map_err(|_| "restore handshake failed")?;
        MachineClient::with_interceptor(channel, proof)
            .create(request)
            .await
            .err()
            .ok_or("restore reply unexpectedly delivered")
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
    Err("restore response transport disconnected".into())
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

    #[tokio::test]
    async fn generated_client_loses_response_after_single_request() {
        let (client, mut server) = tokio::io::duplex(65536);
        let simulate = async {
            let mut preface = [0; 24];
            server.read_exact(&mut preface).await.unwrap();
            assert_eq!(&preface, b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n");
            server.write_all(SETTINGS).await.unwrap();
            loop {
                let mut header = [0; 9];
                server.read_exact(&mut header).await.unwrap();
                let n = u32::from_be_bytes([0, header[0], header[1], header[2]]) as usize;
                server.read_exact(&mut vec![0; n]).await.unwrap();
                if header[3] == 0 && header[4] & 1 != 0 {
                    assert_eq!(&header[5..], &[0, 0, 0, 1]);
                    break;
                }
            }
            server.write_all(&[HEADERS, DATA].concat()).await.unwrap();
        };
        let rpc = call(
            client,
            Endpoint::from_static("http://localhost"),
            Proof::new("test").unwrap(),
            CreateRequest::default(),
        );
        let (status, ()) = timeout(Duration::from_secs(3), async {
            tokio::join!(rpc, simulate)
        })
        .await
        .unwrap();
        assert_eq!(
            status.unwrap_err(),
            "restore response transport disconnected"
        );
    }
}
