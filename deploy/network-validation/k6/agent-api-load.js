import encoding from "k6/encoding";
import execution from "k6/execution";
import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";

const MAX_TOKEN_LIFETIME_SECONDS = 300;
const RATE_LIMIT_MIN_DURATION_SECONDS = 125;

function requiredEnvironment(name) {
  const value = __ENV[name] || "";
  if (!value || value !== value.trim()) {
    throw new Error(`${name} is required and must not contain surrounding whitespace`);
  }
  return value;
}

function integerEnvironment(name, minimum, maximum, fallback = null) {
  const raw = __ENV[name];
  if ((raw === undefined || raw === "") && fallback !== null) {
    return fallback;
  }
  if (!/^[0-9]+$/.test(raw || "")) {
    throw new Error(`${name} must be an integer`);
  }
  const value = Number(raw);
  if (!Number.isSafeInteger(value) || value < minimum || value > maximum) {
    throw new Error(`${name} must be between ${minimum} and ${maximum}`);
  }
  return value;
}

function parseHttpsOrigin(raw) {
  const match = /^https:\/\/([^/:?#@]+)(?::([0-9]{1,5}))?\/?$/.exec(raw);
  if (!match) {
    throw new Error("VPSAGG_CONTROL_URL must be an HTTPS origin without credentials, path, query, or fragment");
  }
  const hostname = match[1].toLowerCase();
  const labels = hostname.split(".");
  if (
    hostname.length > 253 ||
    labels.some(
      (label) =>
        !label ||
        label.length > 63 ||
        !/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(label),
    )
  ) {
    throw new Error("VPSAGG_CONTROL_URL must contain a valid DNS name or IPv4 address");
  }
  if (match[2] && Number(match[2]) > 65535) {
    throw new Error("VPSAGG_CONTROL_URL contains an invalid port");
  }
  return {
    baseUrl: raw.replace(/\/$/, ""),
    hostname,
  };
}

function parseDurationSeconds(raw) {
  const match = /^([1-9][0-9]*)(s|m)$/.exec(raw);
  if (!match) {
    throw new Error("VPSAGG_AGENT_V2_DURATION must be a positive whole number of seconds or minutes (for example, 120s or 2m)");
  }
  const multiplier = match[2] === "m" ? 60 : 1;
  const seconds = Number(match[1]) * multiplier;
  if (!Number.isSafeInteger(seconds) || seconds > 3600) {
    throw new Error("VPSAGG_AGENT_V2_DURATION must not exceed 60m");
  }
  return seconds;
}

function decodeTokenClaims(token) {
  if (token.length > 16 * 1024 || token.split(".").length !== 3) {
    throw new Error("VPSAGG_AGENT_V2_TOKEN must be a bounded JWT");
  }
  try {
    const claims = JSON.parse(encoding.b64decode(token.split(".")[1], "rawurl", "s"));
    if (!claims || typeof claims !== "object" || Array.isArray(claims)) {
      throw new Error("claims are not an object");
    }
    return claims;
  } catch (_) {
    throw new Error("VPSAGG_AGENT_V2_TOKEN has an invalid JWT claims segment");
  }
}

function validateTokenWindow(token, durationSeconds, safetySeconds) {
  const claims = decodeTokenClaims(token);
  const issuedAt = claims.iat;
  const expiresAt = claims.exp;
  const now = Math.floor(Date.now() / 1000);
  if (!Number.isInteger(issuedAt) || !Number.isInteger(expiresAt)) {
    throw new Error("VPSAGG_AGENT_V2_TOKEN must contain integer iat and exp claims");
  }
  if (expiresAt <= issuedAt || expiresAt - issuedAt > MAX_TOKEN_LIFETIME_SECONDS) {
    throw new Error("VPSAGG_AGENT_V2_TOKEN lifetime must be positive and no longer than 300 seconds");
  }
  if (issuedAt > now + 15 || expiresAt <= now) {
    throw new Error("VPSAGG_AGENT_V2_TOKEN is not currently usable according to the runner clock");
  }
  if (claims.nbf !== undefined && (!Number.isInteger(claims.nbf) || claims.nbf > now + 15)) {
    throw new Error("VPSAGG_AGENT_V2_TOKEN has an invalid or future nbf claim");
  }
  const confirmation = claims.cnf;
  if (
    !confirmation ||
    typeof confirmation !== "object" ||
    Array.isArray(confirmation) ||
    Object.keys(confirmation).length !== 1 ||
    !/^[A-Za-z0-9_-]{43}$/.test(confirmation["x5t#S256"] || "")
  ) {
    throw new Error("VPSAGG_AGENT_V2_TOKEN must contain exactly one cnf.x5t#S256 certificate binding");
  }
  if (expiresAt - now < durationSeconds + safetySeconds) {
    throw new Error(
      `VPSAGG_AGENT_V2_TOKEN must remain valid for the ${durationSeconds}s run plus a ${safetySeconds}s safety margin`,
    );
  }
}

function header(response, name) {
  const wanted = name.toLowerCase();
  for (const key of Object.keys(response.headers || {})) {
    if (key.toLowerCase() === wanted) {
      return String(response.headers[key]);
    }
  }
  return "";
}

const control = parseHttpsOrigin(requiredEnvironment("VPSAGG_CONTROL_URL"));
const token = requiredEnvironment("VPSAGG_AGENT_V2_TOKEN");
const certificateFile = requiredEnvironment("VPSAGG_AGENT_V2_CERT_FILE");
const privateKeyFile = requiredEnvironment("VPSAGG_AGENT_V2_KEY_FILE");
const privateKeyPassword = __ENV.VPSAGG_AGENT_V2_KEY_PASSWORD || "";
const loadMode = requiredEnvironment("VPSAGG_AGENT_V2_LOAD_MODE");
if (loadMode !== "authorized" && loadMode !== "rate-limit") {
  throw new Error("VPSAGG_AGENT_V2_LOAD_MODE must be exactly authorized or rate-limit");
}

const duration = requiredEnvironment("VPSAGG_AGENT_V2_DURATION");
const durationSeconds = parseDurationSeconds(duration);
const tokenSafetySeconds = integerEnvironment(
  "VPSAGG_AGENT_V2_TOKEN_SAFETY_SECONDS",
  10,
  60,
  15,
);
validateTokenWindow(token, durationSeconds, tokenSafetySeconds);

const requestBudget = integerEnvironment(
  "VPSAGG_AGENT_V2_BUDGET_PER_MINUTE",
  1,
  10_000,
);
const ratePerMinute = integerEnvironment(
  "VPSAGG_AGENT_V2_RATE_PER_MINUTE",
  1,
  100_000,
);
const defaultReserve = Math.max(1, Math.ceil(requestBudget * 0.1));
const budgetReserve = integerEnvironment(
  "VPSAGG_AGENT_V2_BUDGET_RESERVE",
  1,
  10_000,
  defaultReserve,
);
const minimum429 = integerEnvironment("VPSAGG_AGENT_V2_MIN_429", 1, 10_000, 10);

if (loadMode === "authorized") {
  if (budgetReserve >= requestBudget || ratePerMinute > requestBudget - budgetReserve) {
    throw new Error(
      "authorized mode requires rate <= workload request budget - non-zero reserve",
    );
  }
} else {
  if (durationSeconds < RATE_LIMIT_MIN_DURATION_SECONDS) {
    throw new Error(
      `rate-limit mode requires at least ${RATE_LIMIT_MIN_DURATION_SECONDS}s so the run contains a complete server budget window`,
    );
  }
  if (ratePerMinute < requestBudget + minimum429) {
    throw new Error(
      "rate-limit mode requires rate >= workload request budget + minimum expected 429 responses",
    );
  }
}

const preAllocatedVUs = integerEnvironment(
  "VPSAGG_AGENT_V2_PRE_ALLOCATED_VUS",
  1,
  10_000,
  20,
);
const maxVUs = integerEnvironment(
  "VPSAGG_AGENT_V2_MAX_VUS",
  preAllocatedVUs,
  10_000,
  Math.max(preAllocatedVUs, 200),
);

const tlsClient = {
  domains: [control.hostname],
  cert: open(certificateFile),
  key: open(privateKeyFile),
};
if (privateKeyPassword) {
  tlsClient.password = privateKeyPassword;
}

const identity200 = new Counter("agent_v2_identity_200");
const identity429 = new Counter("agent_v2_identity_429");
const unexpectedResponses = new Counter("agent_v2_unexpected_responses");
let runtimeOptionsChecked = false;

function enforceRuntimeSafetyOptions() {
  if (runtimeOptionsChecked) {
    return;
  }
  const actual = execution.test.options;
  if (actual.insecureSkipTLSVerify) {
    execution.test.abort("refusing to run with TLS server verification disabled");
  }
  if (actual.httpDebug) {
    execution.test.abort("refusing to run with HTTP debug because it exposes the bearer token");
  }
  if (actual.maxRedirects !== 0) {
    execution.test.abort("refusing to run when redirects can forward workload credentials");
  }
  runtimeOptionsChecked = true;
}

const thresholds = {
  checks: ["rate==1"],
  dropped_iterations: ["count==0"],
  http_req_failed: ["rate==0"],
  agent_v2_identity_200: ["count>0"],
  agent_v2_unexpected_responses: ["count==0"],
};
if (loadMode === "authorized") {
  thresholds.http_req_duration = ["p(95)<1000", "p(99)<2000"];
} else {
  thresholds.agent_v2_identity_429 = [`count>=${minimum429}`];
}

http.setResponseCallback(
  loadMode === "rate-limit" ? http.expectedStatuses(200, 429) : http.expectedStatuses(200),
);

export const options = {
  scenarios: {
    [loadMode === "authorized" ? "agent_v2_authorized_reads" : "agent_v2_rate_limit"]: {
      executor: "constant-arrival-rate",
      rate: ratePerMinute,
      timeUnit: "1m",
      duration,
      preAllocatedVUs,
      maxVUs,
      gracefulStop: "5s",
    },
  },
  thresholds,
  tlsAuth: [tlsClient],
  insecureSkipTLSVerify: false,
  maxRedirects: 0,
  discardResponseBodies: true,
  tags: {
    endpoint: "agent-v2-identity",
    load_mode: loadMode,
    configured_workload_budget: String(requestBudget),
    configured_rate: String(ratePerMinute),
  },
};

export default function () {
  // Check consolidated options at runtime so CLI/environment overrides cannot
  // silently weaken the script's TLS, logging, or redirect protections.
  enforceRuntimeSafetyOptions();
  // The verified TLS peer is the only party allowed to derive and forward the
  // certificate fingerprint. This client deliberately sends no assertion header.
  const response = http.get(`${control.baseUrl}/api/agent/v2/identity`, {
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/json",
      "Cache-Control": "no-store",
    },
    redirects: 0,
  });

  const noStore = header(response, "Cache-Control").toLowerCase().includes("no-store");
  const retryAfter = header(response, "Retry-After");
  const isAuthorizedResponse = response.status === 200 && noStore;
  const isRateLimitResponse = response.status === 429 && noStore && retryAfter === "60";

  if (response.status === 200) {
    identity200.add(1);
  } else if (loadMode === "rate-limit" && response.status === 429) {
    identity429.add(1);
  } else {
    unexpectedResponses.add(1);
  }

  check(response, {
    "identity response matches the selected contract": () =>
      isAuthorizedResponse || (loadMode === "rate-limit" && isRateLimitResponse),
  });
}
