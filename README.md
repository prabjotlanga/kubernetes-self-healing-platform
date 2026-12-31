# Kubernetes Self-Healing Platform

A Python controller detects bad releases of a simulated inference API, restores a known-good configuration and verifies that service has recovered. The project runs in a dedicated **kind** cluster. An offline replay exercises the same policy without Docker, credentials or cloud resources.

[Recorded run](#watch-a-recorded-kubernetes-run) · [Architecture](#application-architecture) · [Offline demo](#try-the-offline-demo) · [Kubernetes setup](#run-on-kubernetes) · [Test results](#observed-recovery-times) · [Operations](#operate-the-lab)

## Watch a recorded Kubernetes run

1. Open [Recovery checks](https://github.com/prabjotlanga/kubernetes-self-healing-platform/actions/workflows/checks.yml) and select a recent successful run that includes the **kubernetes-recovery** artifact. Sign in to GitHub to download artifacts. To start a fresh run with write access, choose **Run workflow**.
2. Download and extract **kubernetes-recovery**. Open `kubernetes-recovery.html` in a browser and click **Replay**. The recording works offline. The adjacent JSON file contains the same observations for analysis.
3. Select **Stalled rollout**. Compare **Target** and **Served by** in the decision log. The old release can still handle requests while Kubernetes tries to start the new one. Switch to **Slow predictions** to see HTTP 200 responses exceed the latency limit.

The recording uses actual controller observations from a disposable kind cluster. Playback advances one observation at a time. The clock starts at the last healthy baseline sample and the measured duration starts when the verification script injects the fault. GitHub retains each artifact for 30 days. Run `make verify` against your local lab to generate the same two files.

## Application architecture

A pod can be ready and still return an error to every customer. The **healer** checks both what Kubernetes reports about the rollout and what a caller gets from the prediction API.

```mermaid
flowchart TB
    CLI["Operator · make errors"]
    UI["Browser · localhost:9090"]
    subgraph K["Local Kubernetes cluster · kind"]
        API["Kubernetes API"]
        subgraph NS["Namespace · healing-lab"]
            M["Prometheus · optional"]
            HS["Healer Service · 9090"]
            H["Python controller · healer"]
            S["Inference Service · 8080"]
            D["Inference Deployment"]
            P["Inference pods · 2 desired"]
        end
    end
    CLI -->|"Set MODEL_RELEASE"| API
    UI -->|"Port forward"| HS
    M -.->|"Scrape /metrics"| HS
    HS -->|"Dashboard, status and metrics"| H
    H -->|"Read status or patch release"| API
    H -->|"GET /predict"| S
    API -->|"Read or update"| D
    D -->|"Roll out via ReplicaSets"| P
    S -->|"Route to a ready pod"| P
```

**Follow the two paths from the controller.** The [Kubernetes client](healer/cluster.py) reads the Deployment to find the requested release, replica counts and rollout conditions. It also sends a request through the inference Service and records the HTTP status, latency and responding release. A header called `X-Model-Release` lets it distinguish an old pod's response from the new release during a rollout.

The [controller](healer/controller.py) evaluates both observations, records its decision and waits three seconds before the next cycle. The [dashboard](healer/dashboard.html) shows these decisions through `/api/status`. Optional Prometheus collects metrics and evaluates alerts independently. Recovery continues even when the dashboard is closed and Prometheus is absent.

### Walk through an HTTP 503 incident

1. **Inject a bad release.** Run `make errors`. Kubernetes changes the Deployment's pod template from `MODEL_RELEASE=v1` to `v2-errors` and starts a rolling update.
2. **Observe the failure.** The [demo API](healer/workload.py) still answers `/live` and `/ready` with HTTP 200. Kubernetes keeps the pods in service, but `/predict` returns HTTP 503. The controller waits for the rollout to complete before counting those failures.
3. **Decide whether to act.** The [repair policy](healer/policy.py) requires three consecutive 503 responses from the same target release and Deployment generation. It checks that automatic repairs are enabled, the Deployment has opted in and the 60-second cooldown has expired.
4. **Restore the baseline.** The controller sends one conditional patch to set `MODEL_RELEASE=v1` and record the repair time. If another rollout changed the Deployment since the read, Kubernetes rejects the patch and the controller starts observing again.
5. **Verify recovery.** Kubernetes brings the stable pods back into service. The dashboard shows **Healthy** only when the rollout is complete and two consecutive requests return HTTP 200 from the target release in 500 ms or less.

**Try the opposite failure with `make unready`.** The old pods can keep returning HTTP 200 while the new pods fail readiness. Here the controller watches for Kubernetes to report `ProgressDeadlineExceeded` after 30 seconds without rollout progress. Three consecutive observations of that condition qualify the approved release for repair.

## Try the offline demo

Use Python 3.10+ and Make. The application and tests use the Python standard library.

```sh
make test
make demo
open recovery-demo.html    # macOS, or open the file in your browser
```

Select an incident and click **Replay**. Drag the time slider to inspect the target release, HTTP responses, latency and controller decisions. The demo simulates time and Kubernetes state. Its recovery times are illustrative.

## Run on Kubernetes

Start Docker and install [kind](https://kind.sigs.k8s.io/docs/user/quick-start/) and [kubectl](https://kubernetes.io/docs/tasks/tools/). On macOS with Homebrew, use `brew install kind` if Docker Desktop already provides kubectl. The first run needs network access to pull the kind node and Python images.

```sh
make up
make status
make dashboard
```

Open [localhost:9090](http://localhost:9090) and leave the port-forward running. In a second terminal, run one fault command at a time. Wait for **Healthy** and a target of **v1** before injecting the next fault. The cooldown can delay the next repair by up to a minute.

| Command | Injected release | Evidence the controller looks for |
| --- | --- | --- |
| `make errors` | `v2-errors` | Pods are ready but a request to /predict returns HTTP 503 |
| `make slow` | `v2-slow` | Successful predictions take over 500 ms |
| `make unready` | `v2-unready` | New pods fail readiness and the rollout exceeds its progress deadline |

Run `make verify` from a healthy baseline to inject all three failures in sequence. It waits for the repair counter to increase by one, the release to return to v1, ready replicas to match the desired count and the controller to confirm recovery. This takes several minutes and includes cooldown time. The GitHub Actions workflow also installs Prometheus, validates its configuration and checks that the live metrics show a healthy controller and all three repairs before removing the cluster.

### Observed recovery times

In [this GitHub Actions run](https://github.com/prabjotlanga/kubernetes-self-healing-platform/actions/runs/52993142968), all 22 tests passed and the kind cluster recovered from all three releases. The verification script measured elapsed time from the release change until it observed a healthy v1 Deployment and exactly one additional repair.

| Incident | Time to verified recovery |
| --- | ---: |
| HTTP 503 responses | 16.5 s |
| Slow predictions | 63.5 s |
| Stalled rollout | 61.4 s |

The tests ran back to back. The second and third measurements include time spent waiting for the previous repair's 60-second cooldown. These numbers describe one run, so they should not be used to compare failure types or predict production recovery times.

## Recovery decisions

```mermaid
flowchart TD
  D["Read Deployment and probe service"] --> S{"Rollout state"}
  S -->|In progress| W["Wait for the next cycle"]
  S -->|Complete| H{"Response from target?"}
  S -->|Deadline exceeded| F{"Approved failure?"}
  H -->|No| R["Flag for review"]
  H -->|Yes| Q{"HTTP 200 within 500 ms?"}
  Q -->|Yes| V["Verify two consecutive successes"]
  Q -->|No| F
  F -->|No| R
  F -->|Yes| G{"Three observations and all guards pass?"}
  G -->|No| W
  G -->|Yes| A["Patch release to v1"]
  A --> W
```

- The [namespace Role](deploy/base/rbac.yaml) allows only get and patch on the inference Deployment. The controller code restricts which fields it changes.
- The process defaults to dry run. The [lab configuration](deploy/base/healer.yaml) enables repairs explicitly. The controller skips paused, terminating and scaled-to-zero workloads and flags unexpected failure patterns for review.
- The cooldown timestamp persists in a Deployment annotation across controller restarts. Counters and the latest 120 observations stay in memory.

## Operate the lab

| Command | Purpose |
| --- | --- |
| `make logs` | Stream the controller's JSON decisions |
| `make dry-run` | Observe failures without patching the target |
| `make auto` | Re-enable repairs, including for an active eligible fault |
| `make restore` | Manually reset the target to v1 |
| `make monitor` then `make prometheus` | Deploy optional Prometheus and forward its UI to [localhost:9091](http://localhost:9091) |
| `make render` | Render both manifest sets with kubectl kustomize |
| `make deploy` | Rebuild and reload the local image after changing code |
| `make down` | Delete the dedicated healing-lab kind cluster and its ephemeral data |

The Makefile uses a private kubeconfig in `.kube/config` and an explicit `kind-healing-lab` context. To investigate a stuck rollout, run the following commands from the repository root.

```sh
kubectl --kubeconfig .kube/config --context kind-healing-lab -n healing-lab describe deployment inference
kubectl --kubeconfig .kube/config --context kind-healing-lab -n healing-lab get events --sort-by=.metadata.creationTimestamp
```

With the dashboard forwarded, inspect [status JSON](http://localhost:9090/api/status) or [Prometheus metrics](http://localhost:9090/metrics). Prometheus scrapes every five seconds and evaluates alerts for controller outages and sustained unhealthy state. No external notifications are configured.

Useful PromQL queries include `increase(healer_repairs_total[15m])` for recent repairs and `rate(healer_bad_probes_total[5m]) / rate(healer_probes_total[5m])` for the fraction of synthetic probes that failed or exceeded the latency limit.

## Scope and limitations

This is a single-controller learning lab with a deterministic HTTP workload. It restores one environment variable to a fixed baseline. It does not run an ML model, undo arbitrary image changes or repair a cluster-wide outage. Synthetic probes sample one response at a time and do not measure production traffic. Keep the unauthenticated dashboard and Prometheus local. Before adapting this to a shared cluster, review patch privileges, enforce field restrictions with admission policy, persist audit history and coordinate with any GitOps reconciler.
