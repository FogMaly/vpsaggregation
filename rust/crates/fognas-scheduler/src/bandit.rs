//! EWMA + UCB1 Multi-Armed Bandit provider selector with dual-layer AIMD concurrency control.

use std::collections::{HashMap, HashSet};
use std::time::{Duration, Instant};

#[derive(Debug, Clone)]
pub struct SchedulerConfig {
    /// Minimum global concurrent streams across all active files.
    pub min_global_lanes: usize,
    /// Initial global concurrent stream budget (prevents cold-start 40-stream congestion).
    pub initial_global_lanes: usize,
    /// Hard ceiling on global concurrent streams (e.g. 16–20 for typical broadband/NAS uplinks).
    pub max_global_lanes: usize,
    /// Reserved fast-lane slots for small files (<= 16 MiB) and FGMB micro-bundles.
    pub fast_lane_reserved: usize,
    /// Number of fastest providers to concentrate ~85% of traffic on.
    pub top_k_providers: usize,
    /// Minimum elapsed seconds before hedging an in-flight slow chunk.
    pub hedge_min_elapsed: Duration,
    /// Minimum remaining ETA seconds to trigger a speculative hedge.
    pub hedge_min_eta_secs: f64,
    /// Trigger hedge when `current_eta > hedge_eta_ratio * candidate_eta`.
    pub hedge_eta_ratio: f64,
    /// Maximum concurrent racing attempts for the same chunk.
    pub max_hedges_per_chunk: usize,
    /// Minimum chunk size eligible for endgame sub-block splitting.
    pub min_split_bytes: u64,
    /// Supervisor tick interval for checking slow/stalled chunks.
    pub supervisor_tick: Duration,
}

impl Default for SchedulerConfig {
    fn default() -> Self {
        Self {
            min_global_lanes: 4,
            initial_global_lanes: 12,
            max_global_lanes: 16,
            fast_lane_reserved: 2,
            top_k_providers: 5,
            hedge_min_elapsed: Duration::from_millis(800),
            hedge_min_eta_secs: 1.5,
            hedge_eta_ratio: 2.0,
            max_hedges_per_chunk: 2,
            min_split_bytes: 1024 * 1024,
            supervisor_tick: Duration::from_millis(120),
        }
    }
}

#[derive(Debug, Clone)]
pub struct ProviderConfig {
    pub provider_id: String,
    pub parallelism_cap: usize,
}

#[derive(Debug, Clone)]
pub struct ProviderSnapshot {
    pub provider_id: String,
    pub ewma_bps: f64,
    pub ewma_ttfb_ms: f64,
    pub current_window: usize,
    pub active_lanes: usize,
    pub completed_samples: u64,
    pub failure_streak: u32,
}

#[derive(Debug, Clone)]
struct ProviderLinkState {
    provider_id: String,
    hard_cap: usize,
    current_window: usize,
    active_lanes: usize,
    ewma_bps: f64,
    ewma_ttfb_ms: f64,
    completed_samples: u64,
    total_bytes: u64,
    failure_streak: u32,
    cooldown_until: Option<Instant>,
    is_exploratory_active: bool,
}

impl ProviderLinkState {
    fn new(provider_id: String, hard_cap: usize) -> Self {
        let cap = hard_cap.clamp(1, 16);
        Self {
            provider_id,
            hard_cap: cap,
            // Start conservative (max 2) so 10 cold nodes don't blast 40 streams simultaneously
            current_window: cap.min(2),
            active_lanes: 0,
            ewma_bps: 0.0,
            ewma_ttfb_ms: 150.0,
            completed_samples: 0,
            total_bytes: 0,
            failure_streak: 0,
            cooldown_until: None,
            is_exploratory_active: false,
        }
    }

    fn is_cooled_down(&self, now: Instant) -> bool {
        self.cooldown_until.is_some_and(|until| now < until)
    }

    fn has_free_slot(&self, now: Instant) -> bool {
        !self.is_cooled_down(now) && self.active_lanes < self.current_window
    }

    fn predicted_eta_secs(&self, bytes: u64) -> f64 {
        let rate = if self.ewma_bps > 1.0 {
            self.ewma_bps
        } else {
            // Unmeasured optimistic prior (2 MiB/s) to encourage quick initial probing
            2.0 * 1024.0 * 1024.0
        };
        (self.ewma_ttfb_ms / 1000.0) + (bytes as f64 / rate)
    }
}

/// Shared adaptive provider selector + dual-layer AIMD concurrency controller.
pub struct AdaptiveProviderPool {
    cfg: SchedulerConfig,
    providers: HashMap<String, ProviderLinkState>,
    global_budget: usize,
    total_active_lanes: usize,
    active_lanes_peak: usize,
    total_dispatches: u64,
    last_aimd_eval: Instant,
    window_bytes_since_eval: u64,
    prev_window_bps: f64,
    baseline_ttfb_ms: f64,
    window_timeouts: u32,
}

impl AdaptiveProviderPool {
    pub fn new(cfg: SchedulerConfig) -> Self {
        let initial = cfg
            .initial_global_lanes
            .clamp(cfg.min_global_lanes, cfg.max_global_lanes);
        Self {
            cfg,
            providers: HashMap::new(),
            global_budget: initial,
            total_active_lanes: 0,
            active_lanes_peak: 0,
            total_dispatches: 0,
            last_aimd_eval: Instant::now(),
            window_bytes_since_eval: 0,
            prev_window_bps: 0.0,
            baseline_ttfb_ms: 0.0,
            window_timeouts: 0,
        }
    }

    pub fn config(&self) -> &SchedulerConfig {
        &self.cfg
    }

    pub fn register_providers(&mut self, list: &[ProviderConfig]) {
        for p in list {
            self.providers
                .entry(p.provider_id.clone())
                .and_modify(|existing| {
                    existing.hard_cap = p.parallelism_cap.clamp(1, 16);
                    existing.current_window = existing.current_window.min(existing.hard_cap).max(1);
                })
                .or_insert_with(|| {
                    ProviderLinkState::new(p.provider_id.clone(), p.parallelism_cap)
                });
        }
    }

    pub fn global_budget(&self) -> usize {
        self.global_budget
    }

    pub fn total_active_lanes(&self) -> usize {
        self.total_active_lanes
    }

    pub fn active_lanes_peak(&self) -> usize {
        self.active_lanes_peak
    }

    /// Check if a new lane can be allocated given fast-lane reservation policy.
    pub fn can_allocate_lane(&self, is_fast_lane: bool, has_pending_fast_lane: bool) -> bool {
        if self.total_active_lanes >= self.global_budget {
            return false;
        }
        if !is_fast_lane && has_pending_fast_lane {
            let bulk_limit = self
                .global_budget
                .saturating_sub(self.cfg.fast_lane_reserved);
            if self.total_active_lanes >= bulk_limit.max(1) {
                return false;
            }
        }
        true
    }

    fn top_k_set(&self, allowed: &[String]) -> HashSet<String> {
        let mut measured: Vec<(&str, f64)> = allowed
            .iter()
            .filter_map(|id| self.providers.get(id))
            .filter(|st| st.completed_samples > 0 && st.failure_streak == 0)
            .map(|st| (st.provider_id.as_str(), st.ewma_bps))
            .collect();
        measured.sort_by(|a, b| b.1.total_cmp(&a.1));
        measured
            .into_iter()
            .take(self.cfg.top_k_providers.max(1))
            .map(|(id, _)| id.to_string())
            .collect()
    }

    /// Pick the best available provider using Top-K focus + UCB1 exploration, and acquire 1 lane.
    pub fn acquire_provider(
        &mut self,
        allowed: &[String],
        preferred: Option<&str>,
        exclude: &HashSet<String>,
        now: Instant,
    ) -> Option<String> {
        if self.total_active_lanes >= self.global_budget || allowed.is_empty() {
            return None;
        }

        let candidates: Vec<String> = allowed
            .iter()
            .filter(|id| !exclude.contains(*id))
            .filter(|id| self.providers.get(*id).is_some_and(|st| st.has_free_slot(now)))
            .cloned()
            .collect();

        // Fallback: if all non-excluded providers are in cooldown, allow least-penalized with slot
        let candidates = if candidates.is_empty() {
            allowed
                .iter()
                .filter(|id| !exclude.contains(*id))
                .filter(|id| {
                    self.providers
                        .get(*id)
                        .is_some_and(|st| st.active_lanes < st.current_window)
                })
                .cloned()
                .collect()
        } else {
            candidates
        };

        if candidates.is_empty() {
            return None;
        }

        let max_bps = self
            .providers
            .values()
            .map(|st| st.ewma_bps)
            .fold(1.0_f64, f64::max);

        let top_k = self.top_k_set(allowed);
        let exploratory_busy = self.providers.values().any(|st| st.is_exploratory_active);
        let total_t = (self.total_dispatches + 2) as f64;

        // First: probe unmeasured providers quickly (up to 1 lane each) to discover true topology
        if let Some(unmeasured) = candidates.iter().find(|id| {
            self.providers
                .get(*id)
                .is_some_and(|st| st.completed_samples == 0 && st.active_lanes == 0)
        }) {
            return self.commit_acquire(unmeasured.clone(), false);
        }

        // Check if preferred provider is competitive (not >= 2x slower than an available rival)
        if let Some(pref) = preferred {
            if candidates.iter().any(|c| c == pref) {
                let pref_bps = self.providers[pref].ewma_bps;
                let best_rival_bps = candidates
                    .iter()
                    .filter(|c| c.as_str() != pref)
                    .map(|c| self.providers[c].ewma_bps)
                    .fold(0.0_f64, f64::max);
                if pref_bps >= best_rival_bps * 0.55 && top_k.contains(pref) {
                    return self.commit_acquire(pref.to_string(), false);
                }
            }
        }

        // Score candidates: Top-K providers get direct throughput priority; non-Top-K use UCB1 exploration
        // (capped to at most 1 exploratory slot globally so slow nodes can never flood the uplink!)
        let mut best_id: Option<String> = None;
        let mut best_score = f64::NEG_INFINITY;
        let mut best_is_explore = false;

        for id in &candidates {
            let st = &self.providers[id];
            let in_top_k = top_k.is_empty() || top_k.contains(id);
            if !in_top_k && exploratory_busy {
                continue;
            }
            let norm_rate = st.ewma_bps / max_bps;
            let penalty = (st.failure_streak as f64) * 0.45
                + (st.active_lanes as f64 / (st.current_window.max(1) as f64)) * 0.12;
            let score = if in_top_k {
                norm_rate - penalty + 0.15
            } else {
                // UCB1 exploration bonus
                let explore_bonus =
                    0.35 * (total_t.ln() / ((st.completed_samples + 1) as f64)).sqrt();
                norm_rate + explore_bonus - penalty
            };
            if score > best_score {
                best_score = score;
                best_id = Some(id.clone());
                best_is_explore = !in_top_k;
            }
        }

        // If all Top-K are saturated and exploratory was busy, fall back to best remaining candidate
        let chosen = best_id.or_else(|| {
            candidates
                .into_iter()
                .max_by(|a, b| self.providers[a].ewma_bps.total_cmp(&self.providers[b].ewma_bps))
        })?;

        self.commit_acquire(chosen, best_is_explore)
    }

    /// Find an idle faster provider to launch a preemptive tail hedge against a slow in-flight chunk.
    pub fn acquire_hedge_provider(
        &mut self,
        allowed: &[String],
        already_racing: &HashSet<String>,
        current_eta_secs: f64,
        bytes_remaining: u64,
        now: Instant,
    ) -> Option<String> {
        if self.total_active_lanes >= self.global_budget {
            return None;
        }
        if current_eta_secs < self.cfg.hedge_min_eta_secs {
            return None;
        }

        let mut best: Option<(String, f64)> = None;
        for id in allowed {
            if already_racing.contains(id) {
                continue;
            }
            let Some(st) = self.providers.get(id) else {
                continue;
            };
            if !st.has_free_slot(now) || st.failure_streak > 0 {
                continue;
            }
            let cand_eta = st.predicted_eta_secs(bytes_remaining);
            if current_eta_secs >= cand_eta * self.cfg.hedge_eta_ratio {
                if best.as_ref().is_none_or(|(_, b_eta)| cand_eta < *b_eta) {
                    best = Some((id.clone(), cand_eta));
                }
            }
        }

        let (winner, _) = best?;
        self.commit_acquire(winner, false)
    }

    fn commit_acquire(&mut self, provider_id: String, is_exploratory: bool) -> Option<String> {
        let st = self.providers.get_mut(&provider_id)?;
        st.active_lanes += 1;
        if is_exploratory {
            st.is_exploratory_active = true;
        }
        self.total_active_lanes += 1;
        self.active_lanes_peak = self.active_lanes_peak.max(self.total_active_lanes);
        self.total_dispatches += 1;
        Some(provider_id)
    }

    /// Release lane & update EWMA throughput, TTFB, and dual-layer AIMD windows on success.
    pub fn record_success(
        &mut self,
        provider_id: &str,
        bytes: u64,
        elapsed: Duration,
        ttfb: Duration,
        now: Instant,
    ) {
        let elapsed_s = elapsed.as_secs_f64().max(0.001);
        let sample_bps = bytes as f64 / elapsed_s;
        let sample_ttfb_ms = ttfb.as_secs_f64() * 1000.0;

        if self.baseline_ttfb_ms <= 0.0 {
            self.baseline_ttfb_ms = sample_ttfb_ms.max(10.0);
        } else {
            self.baseline_ttfb_ms = self.baseline_ttfb_ms * 0.95 + sample_ttfb_ms.min(self.baseline_ttfb_ms * 2.0) * 0.05;
        }

        let top_bps = self
            .providers
            .values()
            .map(|p| p.ewma_bps)
            .fold(sample_bps, f64::max);

        if let Some(st) = self.providers.get_mut(provider_id) {
            st.active_lanes = st.active_lanes.saturating_sub(1);
            st.is_exploratory_active = false;
            st.failure_streak = 0;
            st.cooldown_until = None;
            st.completed_samples += 1;
            st.total_bytes = st.total_bytes.saturating_add(bytes);
            if st.ewma_bps <= 0.0 {
                st.ewma_bps = sample_bps;
                st.ewma_ttfb_ms = sample_ttfb_ms;
            } else {
                // Fast-reacting EWMA (alpha=0.35) so route changes adapt within 2-3 chunks
                st.ewma_bps = st.ewma_bps * 0.65 + sample_bps * 0.35;
                st.ewma_ttfb_ms = st.ewma_ttfb_ms * 0.70 + sample_ttfb_ms * 0.30;
            }

            // Per-provider AIMD window growth/shrink
            if st.ewma_bps >= top_bps * 0.40 && st.ewma_ttfb_ms <= self.baseline_ttfb_ms * 2.5 {
                if st.current_window < st.hard_cap {
                    st.current_window += 1;
                }
            } else if st.ewma_bps < top_bps * 0.15 && st.current_window > 1 {
                // Keep genuinely slow nodes pinned to 1 stream so they don't bloat queues
                st.current_window = 1;
            }
        }
        self.total_active_lanes = self.total_active_lanes.saturating_sub(1);
        self.window_bytes_since_eval = self.window_bytes_since_eval.saturating_add(bytes);
        self.maybe_adjust_global_aimd(now);
    }

    /// Release lane & penalize provider on timeout/network failure.
    pub fn record_failure(&mut self, provider_id: &str, is_timeout: bool, now: Instant) {
        if let Some(st) = self.providers.get_mut(provider_id) {
            st.active_lanes = st.active_lanes.saturating_sub(1);
            st.is_exploratory_active = false;
            st.failure_streak = st.failure_streak.saturating_add(1);
            st.current_window = 1;
            let cooldown_secs = match st.failure_streak {
                1 => 5,
                2 => 15,
                _ => 30,
            };
            st.cooldown_until = Some(now + Duration::from_secs(cooldown_secs));
            // Decay perceived speed so hedges immediately prefer healthy rivals
            st.ewma_bps *= 0.4;
        }
        self.total_active_lanes = self.total_active_lanes.saturating_sub(1);
        if is_timeout {
            self.window_timeouts += 1;
        }
        self.maybe_adjust_global_aimd(now);
    }

    /// Release lane without penalty (e.g., when cancelled because a hedged sibling won).
    pub fn record_cancelled(&mut self, provider_id: &str) {
        if let Some(st) = self.providers.get_mut(provider_id) {
            st.active_lanes = st.active_lanes.saturating_sub(1);
            st.is_exploratory_active = false;
            // Gentle shrink if this provider lost a race so faster providers get more slots
            if st.current_window > 1 {
                st.current_window -= 1;
            }
        }
        self.total_active_lanes = self.total_active_lanes.saturating_sub(1);
    }

    fn maybe_adjust_global_aimd(&mut self, now: Instant) {
        let elapsed = now.duration_since(self.last_aimd_eval);
        if elapsed < Duration::from_secs(3) {
            return;
        }
        let cur_bps = self.window_bytes_since_eval as f64 / elapsed.as_secs_f64().max(0.1);
        if self.window_timeouts >= 2 {
            self.global_budget = ((self.global_budget as f64) * 0.75)
                .floor()
                .max(self.cfg.min_global_lanes as f64) as usize;
        } else if self.prev_window_bps > 0.0 && cur_bps > self.prev_window_bps * 1.05 {
            self.global_budget = (self.global_budget + 1).min(self.cfg.max_global_lanes);
        }
        self.prev_window_bps = cur_bps;
        self.window_bytes_since_eval = 0;
        self.window_timeouts = 0;
        self.last_aimd_eval = now;
    }

    /// Export measured per-provider rates in Mbit/s for control-plane feedback (`provider_rates_mbps`).
    pub fn rates_mbps(&self) -> HashMap<String, f64> {
        self.providers
            .values()
            .filter(|st| st.completed_samples > 0 && st.ewma_bps > 0.0)
            .map(|st| {
                let mbps = (st.ewma_bps * 8.0 / 1_000_000.0 * 100.0).round() / 100.0;
                (st.provider_id.clone(), mbps)
            })
            .collect()
    }

    pub fn snapshots(&self) -> Vec<ProviderSnapshot> {
        self.providers
            .values()
            .map(|st| ProviderSnapshot {
                provider_id: st.provider_id.clone(),
                ewma_bps: st.ewma_bps,
                ewma_ttfb_ms: st.ewma_ttfb_ms,
                current_window: st.current_window,
                active_lanes: st.active_lanes,
                completed_samples: st.completed_samples,
                failure_streak: st.failure_streak,
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ten_node_mix_concentrates_traffic_on_fast_providers_and_caps_slow_nodes() {
        let mut pool = AdaptiveProviderPool::new(SchedulerConfig::default());
        let configs: Vec<ProviderConfig> = (0..10)
            .map(|i| ProviderConfig {
                provider_id: format!("p{i}"),
                parallelism_cap: 4,
            })
            .collect();
        pool.register_providers(&configs);

        let allowed: Vec<String> = (0..10).map(|i| format!("p{i}")).collect();
        let mut now = Instant::now();
        let empty = HashSet::new();

        // Warm-up: p0, p1, p2 are 80 Mbps (10 MB/s); p3..p9 are 1.6 Mbps (200 KB/s)
        let mut fast_picks = 0usize;
        let mut total_picks = 0usize;
        for step in 0..120 {
            if let Some(pid) = pool.acquire_provider(&allowed, None, &empty, now) {
                let is_fast = matches!(pid.as_str(), "p0" | "p1" | "p2");
                if step >= 15 {
                    total_picks += 1;
                    if is_fast {
                        fast_picks += 1;
                    }
                }
                let elapsed = if is_fast {
                    Duration::from_millis(200) // 2 MiB in 200ms = 10 MB/s
                } else {
                    Duration::from_secs(10) // 2 MiB in 10s = 200 KB/s
                };
                let ttfb = if is_fast {
                    Duration::from_millis(35)
                } else {
                    Duration::from_millis(600)
                };
                pool.record_success(&pid, 2 * 1024 * 1024, elapsed, ttfb, now);
                now += Duration::from_millis(50);
            }
        }

        let fast_ratio = fast_picks as f64 / total_picks.max(1) as f64;
        assert!(
            fast_ratio >= 0.80,
            "expected >= 80% concentration on top 3 fast nodes, got {:.1}%",
            fast_ratio * 100.0
        );

        let rates = pool.rates_mbps();
        assert!(rates["p0"] > 60.0);
        assert!(rates["p9"] < 5.0);
    }
}
