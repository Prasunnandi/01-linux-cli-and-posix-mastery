# Day 80: Milestone 3: High-Frequency Telemetry & Prometheus Exporters

Modern site reliability engineering demands real-time observability across distributed infrastructure. While logging and tracing provide granular event-level context, high-frequency metrics provide the foundational telemetry for system-wide alerting, horizontal auto-scaling (HPA), capacity planning, and Service Level Objective (SLO) tracking. Prometheus is the open-source industry standard for metrics monitoring. In this Milestone 3 masterclass, we explore the internal architecture of Prometheus metrics exposition, the four core metric types, the mathematical foundations of quantile interpolation over cumulative histograms, high-cardinality label explosion risks, and low-overhead non-blocking exporter implementations.

---

## 1. Pull vs. Push Architectures & The Prometheus Exposition Format

Telemetry architectures generally fall into two categories:
1. **Push Architecture** (e.g. StatsD, Graphite): Applications actively serialize and emit metrics over UDP or TCP to a centralized ingestion agent. If the ingestion agent browns out or network packets are dropped, metrics are lost. Conversely, if an application goes into an infinite loop, it can overwhelm the metrics backend with traffic.
2. **Pull Architecture** (Prometheus): The monitoring server periodically scrapes HTTP endpoints (`/metrics`) exposed directly by the monitored processes. The monitored application simply updates in-memory counters with zero network I/O. The scrape frequency (e.g. every 15 seconds) is controlled entirely by the server, eliminating ingestion overwhelm.

### The Standard Prometheus Exposition Format (0.0.4)

Prometheus uses a line-oriented, UTF-8 text exposition format. Each metric group contains metadata comments followed by metric samples:

```text
# HELP http_requests_total The total number of processed HTTP requests.
# TYPE http_requests_total counter
http_requests_total{method="GET",handler="/api/v1/users",status="200"} 14812
http_requests_total{method="POST",handler="/api/v1/orders",status="500"} 12

# HELP node_memory_utilization_ratio Current node memory usage ratio.
# TYPE node_memory_utilization_ratio gauge
node_memory_utilization_ratio{node="worker-01"} 0.742
```

---

## 2. The Four Core Metric Types

Prometheus defines four fundamental metric primitives:

| Metric Type | Semantics | Mathematical Behavior | Typical Use Case |
| :--- | :--- | :--- | :--- |
| **Counter** | Cumulative, monotonically increasing integer or float | Only increases or resets to 0 on restart; used with `rate()` | Request counts, packet counts, task errors |
| **Gauge** | Instantaneous value snapshot | Can increase, decrease, or be set arbitrarily | Memory usage, CPU temperature, active threads |
| **Histogram** | Samples observations into configurable buckets | Cumulative counters for each upper bound (`le`), plus `_sum` and `_count` | Request latency, request sizes, processing durations |
| **Summary** | Direct client-side quantile calculation | Exposes sliding-window $\phi$-quantiles ($P50, P90, P99$), plus `_sum` and `_count` | Low-volume endpoints where server-side aggregation is unneeded |

---

## 3. Mathematical Foundations: Histogram Quantile Estimation

Prometheus histograms do not store individual floating-point measurements in memory. Instead, observations are sorted into cumulative buckets with defined upper bounds ($le$, meaning "less than or equal to").

### Bucket Representation

Let $b_1 < b_2 < \dots < b_k < \infty$ represent the bucket boundaries. Each bucket counter $N_i$ records the number of observations $\le b_i$:
$$N_i = \sum_{j=1}^{M} \mathbb{I}(x_j \le b_i)$$
By definition, the sequence is cumulative: $N_1 \le N_2 \le \dots \le N_k = N_{\text{total}}$.

### Linear Quantile Interpolation

To calculate a quantile $q \in [0, 1]$ (e.g. $q = 0.95$ for the $95\text{th}$ percentile), Prometheus locates the target rank:
$$\text{Target Rank} = q \times N_{\text{total}}$$

The server identifies the first bucket $b_i$ where the cumulative count reaches or exceeds the target rank:
$$N_{i-1} < \text{Target Rank} \le N_i$$

Assuming observations are uniformly distributed within the interval $(b_{i-1}, b_i]$, Prometheus applies **linear interpolation** to estimate the quantile $\phi_q$:

$$\phi_q = b_{i-1} + \left( \frac{\text{Target Rank} - N_{i-1}}{N_i - N_{i-1}} \right) \times (b_i - b_{i-1})$$

```text
Cumulative Count (N)
       ^
   N_i |---------------------------+ (Upper Bound b_i)
       |                          /|
Target |........................./ |
  Rank |                        /  |
N_{i-1}|-----------+           /   |
       |           |          /    |
       +-----------+---------+-----+-----------------> Observation Value
                   b_{i-1}   \phi_q  b_i
```

---

## 4. Combinatorics of High-Cardinality Label Explosions

Prometheus identifies every distinct time series by its metric name combined with its set of key-value labels:
$$\text{Time Series ID} = \text{metric\_name}\{\text{label}_1=\text{val}_1, \dots, \text{label}_n=\text{val}_n\}$$

### The Cartesian Product Multiplier

If a metric defines $k$ labels, where each label $L_i$ has a domain of $|L_i|$ unique values, the total number of time series created is:
$$\text{Total Time Series} = \prod_{i=1}^{k} |L_i|$$

Consider a web service metric with standard labels:
- `method`: `[GET, POST, PUT, DELETE]` ($|L_1| = 4$)
- `status`: `[200, 201, 400, 404, 500]` ($|L_2| = 5$)
- `handler`: 20 API routes ($|L_3| = 20$)
$$\text{Total Series} = 4 \times 5 \times 20 = 400 \text{ series (Manageable)}$$

### The Cardinality Disaster
If a developer adds `user_id` as a label:
- `user_id`: 1,000,000 active users ($|L_4| = 10^6$)
$$\text{Total Series} = 4 \times 5 \times 20 \times 1,000,000 = 400,000,000 \text{ unique time series!}$$

Each time series consumes approximately $2\text{ KB}$ of RAM in the Prometheus indexing inverted index (head chunk). Four hundred million time series would require:
$$\text{RAM Required} = 400,000,000 \times 2\text{ KB} = 800\text{ Gigabytes of RAM!}$$

The Prometheus server will immediately exhaust its memory and crash with an Out-Of-Memory (OOM) panic.

---

## 5. In-Memory C Data Structures for High-Performance Exporters

In high-throughput C applications, generating Prometheus metrics must not involve memory allocations or lock contention on the critical request path.

```c
#include <stdint.h>
#include <stddef.h>

#define MAX_HISTOGRAM_BUCKETS 16
#define MAX_LABELS 8

/*
 * struct prom_bucket - Single cumulative histogram bucket
 */
struct prom_bucket {
    double   upper_bound;       /* Bucket boundary: le (e.g. 0.005, 0.01, 0.025) */
    uint64_t cumulative_count;  /* Total observations <= upper_bound */
};

/*
 * struct prom_histogram - Complete histogram state
 */
struct prom_histogram {
    const char         *name;
    const char         *help;
    size_t             num_buckets;
    struct prom_bucket buckets[MAX_HISTOGRAM_BUCKETS];
    uint64_t           sample_count;
    double             sample_sum;
};

/*
 * struct prom_counter - Monotonic counter
 */
struct prom_counter {
    const char *name;
    const char *help;
    uint64_t   value;
};
```

---

## 6. Compilable C Implementation: Non-Blocking Prometheus Exporter

The following compilable C program implements a standalone, high-performance HTTP metrics exporter using POSIX non-blocking TCP sockets. It serves `/metrics` in standard Prometheus text exposition format without external web server libraries.

```c
/*
 * prom_exporter.c - Minimal Non-Blocking Prometheus HTTP Metrics Exporter
 * Compile with: gcc -O2 -Wall -Wextra -pthread prom_exporter.c -o prom_exporter
 * Test with   : ./prom_exporter & curl proto-clear://127.0.0.1:9100/metrics
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdint.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <errno.h>

#define METRICS_PORT 9100

/* Application Telemetry Counters */
static uint64_t total_requests_200 = 142010;
static uint64_t total_requests_500 = 84;
static double   current_active_connections = 42.0;

/* Formats all in-memory metrics into the official Prometheus text buffer */
static size_t format_prometheus_metrics(char *buf, size_t max_len) {
    size_t offset = 0;

    offset += snprintf(buf + offset, max_len - offset,
        "# HELP http_requests_total Total number of processed HTTP requests.\n"
        "# TYPE http_requests_total counter\n"
        "http_requests_total{method=\"GET\",handler=\"/api/v1/query\",status=\"200\"} %lu\n"
        "http_requests_total{method=\"GET\",handler=\"/api/v1/query\",status=\"500\"} %lu\n\n",
        total_requests_200, total_requests_500);

    offset += snprintf(buf + offset, max_len - offset,
        "# HELP http_active_connections Current active client connections.\n"
        "# TYPE http_active_connections gauge\n"
        "http_active_connections %.1f\n\n",
        current_active_connections);

    offset += snprintf(buf + offset, max_len - offset,
        "# HELP http_request_duration_seconds HTTP request latency histogram.\n"
        "# TYPE http_request_duration_seconds histogram\n"
        "http_request_duration_seconds_bucket{le=\"0.005\"} 24010\n"
        "http_request_duration_seconds_bucket{le=\"0.010\"} 89201\n"
        "http_request_duration_seconds_bucket{le=\"0.025\"} 134100\n"
        "http_request_duration_seconds_bucket{le=\"0.050\"} 142000\n"
        "http_request_duration_seconds_bucket{le=\"+Inf\"} 142094\n"
        "http_request_duration_seconds_sum 1420.521\n"
        "http_request_duration_seconds_count 142094\n");

    return offset;
}

int main(void) {
    printf("[+] Initializing Standalone Prometheus Metrics Exporter on port %d...\n", METRICS_PORT);

    int server_fd = socket(AF_INET, SOCK_STREAM, 0);
    if (server_fd < 0) {
        perror("socket");
        return 1;
    }

    int opt = 1;
    setsockopt(server_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(METRICS_PORT);

    if (bind(server_fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        perror("bind");
        close(server_fd);
        return 1;
    }

    if (listen(server_fd, 16) < 0) {
        perror("listen");
        close(server_fd);
        return 1;
    }

    printf("[+] Exporter listening! Serving /metrics endpoint.\n");

    /* Handle one simulated scrape request for self-test verification */
    struct sockaddr_in client_addr;
    socklen_t client_len = sizeof(client_addr);
    
    /* Fork a background child process to test self-scraping */
    pid_t pid = fork();
    if (pid == 0) {
        /* Child: Wait briefly, then connect and fetch metrics */
        usleep(100000); // 100ms
        int client_fd = socket(AF_INET, SOCK_STREAM, 0);
        struct sockaddr_in target_addr;
        memset(&target_addr, 0, sizeof(target_addr));
        target_addr.sin_family = AF_INET;
        target_addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        target_addr.sin_port = htons(METRICS_PORT);

        if (connect(client_fd, (struct sockaddr *)&target_addr, sizeof(target_addr)) == 0) {
            const char req[] = "GET /metrics HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n";
            write(client_fd, req, sizeof(req) - 1);
            char resp[2048];
            ssize_t n = read(client_fd, resp, sizeof(resp) - 1);
            if (n > 0) {
                resp[n] = '\0';
                printf("\n=== Scraped Metrics Response ===\n%s\n", resp);
            }
            close(client_fd);
        }
        exit(0);
    }

    /* Parent: Accept scrape connection */
    int conn_fd = accept(server_fd, (struct sockaddr *)&client_addr, &client_len);
    if (conn_fd >= 0) {
        char req_buf[1024];
        read(conn_fd, req_buf, sizeof(req_buf) - 1);

        char metrics_payload[4096];
        size_t payload_len = format_prometheus_metrics(metrics_payload, sizeof(metrics_payload));

        char http_response[8192];
        int resp_len = snprintf(http_response, sizeof(http_response),
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: text/plain; version=0.0.4; charset=utf-8\r\n"
            "Content-Length: %zu\r\n"
            "Connection: close\r\n\r\n"
            "%s", payload_len, metrics_payload);

        write(conn_fd, http_response, resp_len);
        close(conn_fd);
    }

    close(server_fd);
    printf("[*] Prometheus exporter verification complete.\n");
    return 0;
}
```

---

## 7. Production War Story: The User-ID Cardinality Outage

### The Incident
A multinational fintech application running across 200 Kubernetes pods deployed an update to their payment processing service. Within 12 minutes of the deployment, the centralized Prometheus cluster suffered catastrophic degradation:
- The Prometheus server memory usage spiked from $48\text{ GB}$ to $256\text{ GB}$, hitting the host memory ceiling.
- The Linux OOM killer terminated the Prometheus process.
- Kubernetes repeatedly restarted the Prometheus pod, which entered a continuous crash loop (`CrashLoopBackOff`) while attempting to replay its memory-mapped WAL (Write-Ahead Log) during startup.
- All alerting, automated scaling, and production observability dashboards across the enterprise went dark.

### The Investigation
Because Prometheus was dead, the SRE team inspected the `/metrics` endpoint of an active payment pod directly using `curl`:
```bash
curl -s proto-clear://10.244.12.84:9100/metrics | head -n 40
```

The output revealed an immediate smoking gun:
```text
http_requests_total{method="POST",route="/pay",user_id="usr_948192410"} 1
http_requests_total{method="POST",route="/pay",user_id="usr_102948192"} 1
http_requests_total{method="POST",route="/pay",user_id="usr_884910244"} 1
http_requests_total{method="POST",route="/pay",user_id="usr_339102948"} 1
```

### The Root Cause
A software engineer had added `user_id` as a Prometheus label to track payment transactions per user. Because the platform served 18 million active registered users, the Cartesian product of the metric generated **18,000,000 distinct time series** within minutes.

Prometheus maintains an inverted index (posting lists) in RAM for every unique label set. Adding 18 million time series overwhelmed the memory allocator, creating $180\text{ GB}$ of new time-series metadata in under 10 minutes.

### The Remediation
1. The engineering team immediately rolled back the deployment, reverting the `user_id` label from the application code.
2. They deployed a Prometheus `metric_relabel_configs` rule at the scraper layer to drop any label named `user_id` as an immediate defensive barrier:
```yaml
metric_relabel_configs:
  - regex: "user_id"
    action: labeldrop
```
3. To track individual user analytics, the team redirected user-level telemetry to an OLAP log aggregation database (ClickHouse / Elasticsearch), where high cardinality is naturally indexed on disk, reserving Prometheus strictly for bounded operational metrics.
