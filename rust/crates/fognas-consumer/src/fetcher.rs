//! Async HTTP/2 + rustls streaming `ChunkFetcher` implementation with instant cancellation
//! and live per-frame byte progress tracking for preemptive tail racing.

use std::collections::HashMap;
use std::path::Path;
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant};

use bytes::BytesMut;
use fognas_proto::schema::ProviderAuthToken;
use fognas_scheduler::racer::{
    BoxFetchFuture, ChunkFetchError, ChunkFetchRequest, ChunkFetchResult, ChunkFetcher,
    ChunkProgressTracker,
};
use reqwest::{header, Certificate, Client};
use tokio_util::sync::CancellationToken;

#[derive(Debug, Clone)]
pub struct JobFetchContext {
    pub plan_id: String,
    pub consumer_id: String,
    /// `provider_id -> ordered list of endpoint URLs`
    pub provider_urls: HashMap<String, Vec<String>>,
    /// Live token map updated by lease renewal
    pub auth_tokens: Arc<RwLock<HashMap<String, ProviderAuthToken>>>,
}

pub struct HttpRangeChunkFetcher {
    http: Client,
    jobs: RwLock<HashMap<String, Arc<JobFetchContext>>>,
    connect_timeout: Duration,
    read_stall_timeout: Duration,
}

impl HttpRangeChunkFetcher {
    pub fn new(
        provider_ca_file: Option<&Path>,
        connect_timeout: Duration,
        read_stall_timeout: Duration,
    ) -> anyhow::Result<Self> {
        let mut builder = Client::builder()
            .user_agent("FogNAS-Rust-Consumer/0.1.0")
            .connect_timeout(connect_timeout)
            .pool_max_idle_per_host(8)
            .pool_idle_timeout(Duration::from_secs(60))
            .tcp_nodelay(true)
            .redirect(reqwest::redirect::Policy::none());
        if !fognas_proto::use_system_proxy() {
            builder = builder.no_proxy();
        }

        if let Some(ca) = provider_ca_file {
            if !ca.is_file() {
                anyhow::bail!("configured provider CA bundle does not exist: {}", ca.display());
            }
            let pem = std::fs::read(ca)?;
            for cert in Certificate::from_pem_bundle(&pem)? {
                builder = builder.add_root_certificate(cert);
            }
        }

        Ok(Self {
            http: builder.build()?,
            jobs: RwLock::new(HashMap::new()),
            connect_timeout,
            read_stall_timeout,
        })
    }

    pub fn register_job(&self, job_id: String, ctx: Arc<JobFetchContext>) {
        self.jobs.write().unwrap().insert(job_id, ctx);
    }

    pub fn unregister_job(&self, job_id: &str) {
        self.jobs.write().unwrap().remove(job_id);
    }
}

impl ChunkFetcher for HttpRangeChunkFetcher {
    fn fetch<'a>(
        &'a self,
        req: ChunkFetchRequest,
        cancel: CancellationToken,
        progress: Arc<ChunkProgressTracker>,
    ) -> BoxFetchFuture<'a> {
        let ctx_opt = self.jobs.read().unwrap().get(&req.job_id).cloned();
        let http = self.http.clone();
        let read_stall = self.read_stall_timeout;
        let connect_to = self.connect_timeout;

        Box::pin(async move {
            let Some(ctx) = ctx_opt else {
                return Err(ChunkFetchError::Fatal(format!(
                    "missing fetch context for job {}",
                    req.job_id
                )));
            };
            let Some(urls) = ctx.provider_urls.get(&req.provider_id) else {
                return Err(ChunkFetchError::Network(format!(
                    "no endpoint URLs for provider {}",
                    req.provider_id
                )));
            };
            let Some(url) = urls.first().cloned() else {
                return Err(ChunkFetchError::Network(format!(
                    "empty endpoint list for provider {}",
                    req.provider_id
                )));
            };

            let token = {
                let guard = ctx.auth_tokens.read().unwrap();
                guard.get(&req.provider_id).map(|t| t.token.clone())
            };

            let end = req.offset + req.length.saturating_sub(1);
            let mut builder = http
                .get(&url)
                .header(header::RANGE, format!("bytes={}-{}", req.offset, end))
                .header("X-VPSAgg-Plan-ID", &ctx.plan_id)
                .header("X-VPSAgg-Consumer-ID", &ctx.consumer_id);

            if let Some(tok) = token {
                builder = builder.bearer_auth(tok);
            }

            let started = Instant::now();
            let mut resp = tokio::select! {
                _ = cancel.cancelled() => return Err(ChunkFetchError::Cancelled),
                res = tokio::time::timeout(connect_to, builder.send()) => {
                    match res {
                        Ok(Ok(r)) => r,
                        Ok(Err(e)) => {
                            let detail = format!("{:#}", anyhow::Error::new(e));
                            return Err(ChunkFetchError::Network(detail));
                        }
                        Err(_) => return Err(ChunkFetchError::Timeout("connect/header timeout".into())),
                    }
                }
            };

            let ttfb = started.elapsed();
            if !(resp.status().is_success() || resp.status() == reqwest::StatusCode::PARTIAL_CONTENT)
            {
                return Err(ChunkFetchError::Network(format!(
                    "provider {} returned HTTP {}",
                    req.provider_id,
                    resp.status()
                )));
            }

            let mut buf = BytesMut::with_capacity(req.length as usize);
            loop {
                let next_chunk = tokio::select! {
                    _ = cancel.cancelled() => return Err(ChunkFetchError::Cancelled),
                    res = tokio::time::timeout(read_stall, resp.chunk()) => {
                        match res {
                            Ok(Ok(c)) => c,
                            Ok(Err(e)) => return Err(ChunkFetchError::Network(e.to_string())),
                            Err(_) => return Err(ChunkFetchError::Timeout("body read stall".into())),
                        }
                    }
                };
                match next_chunk {
                    Some(bytes) => {
                        if buf.len() + bytes.len() > req.length as usize {
                            return Err(ChunkFetchError::Network(
                                "provider sent more bytes than requested range".into(),
                            ));
                        }
                        buf.extend_from_slice(&bytes);
                        progress.add_bytes(bytes.len() as u64, started.elapsed().as_millis() as u64);
                    }
                    None => break,
                }
            }

            if buf.len() as u64 != req.length {
                return Err(ChunkFetchError::Network(format!(
                    "short range body: expected {} got {}",
                    req.length,
                    buf.len()
                )));
            }

            Ok(ChunkFetchResult {
                bytes: buf.freeze(),
                ttfb,
            })
        })
    }
}
