# Kubernetes Cleanup Tool (MSc research prototype)

A rule-based, usage-based tool that finds **idle pods** and **orphaned PVCs** in a Kubernetes cluster and removes them safely.
Built for the MSc in Cloud Computing thesis (National College of Ireland):

*A Portable Framework for the Safe Cleanup of Idle Pods and Orphaned PersistentVolumeClaims Using Usage Checks on AWS EKS and Azure AKS*

Author: Sowmya Kotrappa Hakkandi (x25138898)

The same code and settings were run unchanged on **AWS EKS** and **Azure AKS** and compared with
Kubernetes' built-in garbage collection and the Garbage Collection pattern of Maia et al. (2026).

---

## How the code matches the design

| Layer | File | What it does |
|---|---|---|
| 1. Input | `cleanup_tool/config.py` | Reads and checks `settings.yaml`, connects to the chosen cluster |
| 2. Data Collection | `cleanup_tool/collector.py` | Lists pods, PVCs and workloads (StatefulSets, Deployments, DaemonSets, Jobs, CronJobs); reads the CPU use of each pod 21 times, every 30 seconds over 10 minutes |
| 3. Decision | `cleanup_tool/decision.py` | Applies the rules of the proposed tool (`--rules extended`) or of the base paper tool (`--rules pattern`) |
| 4. Safety and Action | `cleanup_tool/action.py` | Test-only mode; in delete mode: checks each resource again, removes pods first and waits until they are gone, then their PVCs, using the unique ID of each resource |
| 5. Output | `cleanup_tool/output.py` | Writes one CSV row per decision, with the rule and the reason |

`cleanup_tool/main.py` runs the five layers in order.

## Rules of the proposed tool

- **Idle pod:** older than the time limit **and** all 21 CPU readings below the cut-off (5 millicores).
- **Orphaned PVC:** older than the time limit, **no active pod** uses it, **and no workload is set up to use it again**
  (a StatefulSet scaled to zero, a copy the StatefulSet still runs, or a PVC named in a Deployment, DaemonSet, Job or CronJob).
  PVCs left by a StatefulSet scale-down or deletion are leftovers and can be removed.
- **Keep when unsure:** protected namespaces (`kube-system`, `kube-public`, `kube-node-lease`), the
  `cleanup/do-not-delete=true` label, pods created by a controller, pods that are not running, and pods with a missing CPU reading.
- **Before removal (delete mode):** each resource is read again and kept if it has changed.

The **base paper tool** (`--rules pattern`) applies the time limit only: it removes pods older than the limit and PVCs
older than the limit that no pod uses. It has no CPU check and no check before removal.

## Requirements (versions used)

| Item | Version |
|---|---|
| Python | 3.11.9 |
| Kubernetes Python client | 37.0.1 |
| PyYAML | 6.0.3 |
| matplotlib | 3.11.1 |
| pytest | 9.1.1 |
| kubectl | v1.34.1 |
| Cloud tools | AWS console and AWS CLI, Azure CLI |

```powershell
pip install -r requirements.txt
```

## Run the tests (no cluster needed)

```powershell
python -m pytest -q        # expected: 49 passed
```

## Project structure

| Folder or file | Purpose |
|---|---|
| `cleanup_tool/` | The cleanup tool (5 layers) |
| `testbed/` | Test resource script: builds the 19 test cases (40 pods and PVCs) and the answer file `answers.csv` |
| `scoring/` | Results script: compares the decision log with the answers; precision, recall, false-positive and false-negative rates for all, clear and hard cases |
| `experiment/` | Experiment runner: runs every cleaner, time limit and repeat, and records run times |
| `charts/` | Chart script: draws the result charts |
| `tests/` | 49 automated tests |
| `settings.yaml` | Time limit, CPU cut-off, watch period, readings, mode, rules |
| `aws/storageclass-gp3.yaml` | gp3 storage class for EKS (EBS CSI driver, Delete reclaim policy) |
| `rbac.yaml` | Least-access permissions for real use (list, read and delete pods and PVCs; read workloads and CPU use) |

## Test cases

19 test cases with known correct results, fixed by how each resource is built:

- **Clear (1–4):** busy pod, idle pod, PVC in use, PVC with no pod, each at simulated ages of 1, 5, 10 and 20 days.
- **Hard (5–19):** light CPU use, work every 5 minutes, protected pod, PVC used just before removal (delete mode only),
  StatefulSet scaled to zero, PVC of an occasional Job, new PVC waiting for its app, shared PVC, idle pod with its own PVC,
  StatefulSet scale-down leftover, crashed pod, work every 20 minutes, quiet web server behind a Service,
  StatefulSet deleted, Deployment scaled to zero.

The age of each test resource is read from the label `cleanup-test/age-days`, because real creation dates cannot be changed.
`answers.csv` gives the correct result for each resource at 3, 7 and 14 days.

## 1. Create the test clusters

### AWS EKS (eu-west-1)
1. In the AWS console, create an EKS cluster with **Custom configuration** and **EKS Auto Mode off**.
   Add-ons: Amazon VPC CNI, CoreDNS, kube-proxy, Amazon EBS CSI Driver, EKS Pod Identity Agent, Metrics Server.
2. Add a node group of **3 × t3.medium**.
3. Connect and install the gp3 storage class:
```powershell
aws eks update-kubeconfig --region eu-west-1 --name <cluster-name>
kubectl config rename-context (kubectl config current-context) eks
kubectl apply -f aws\storageclass-gp3.yaml
kubectl top nodes
```

### Azure AKS (Denmark East)
The Azure for Students subscription only allows some regions; the B-series size was available in Denmark East.
```powershell
az group create --name thesis-aks-rg --location denmarkeast
az aks create --resource-group thesis-aks-rg --name <cluster-name> --location denmarkeast `
    --node-count 3 --node-vm-size Standard_B2s_v2 --tier free --generate-ssh-keys
az aks get-credentials --resource-group thesis-aks-rg --name <cluster-name>
kubectl config rename-context (kubectl config current-context) aks
kubectl top nodes
```
AKS includes the metrics-server and the `managed-csi` storage class.

## 2. Run the experiment

**Test-only (main results):** builds the test set, runs Kubernetes GC, the base paper tool and the proposed tool
for 3, 7 and 14 days, and scores every run. One CPU watch is shared by all three time limits (about 35 minutes per repeat).
```powershell
python -m experiment --context eks --cluster-name eks --storage-class gp3 --repeats 2
python -m experiment --context aks --cluster-name aks --storage-class managed-csi --repeats 2
```

**Delete mode:** rebuilds the test set before each run, starts the late-arrival pod just before removal (case 8),
and checks the real cluster after the run.
```powershell
python -m experiment --context eks --cluster-name eks --storage-class gp3 --mode delete --limits 7 --cleaners extended
python -m experiment --context aks --cluster-name aks --storage-class managed-csi --mode delete --limits 7 --cleaners extended pattern
```

**One cleaner by hand:**
```powershell
python -m testbed create --context eks --storage-class gp3 --reset
python -m cleanup_tool --settings settings.yaml --context eks --cluster-name eks                    # proposed tool
python -m cleanup_tool --settings settings.yaml --context eks --cluster-name eks --rules pattern    # base paper tool
python -m scoring score --all
python -m scoring observe --context eks --cluster-name eks --time-limit 7                           # Kubernetes GC
```

## 3. Results and charts

| File | Contents |
|---|---|
| `decision_log.csv` | Every decision, the rule, the reason and the CPU readings |
| `results.csv` | Measures for each run (all, clear and hard cases) |
| `results_detail.csv` | One row per resource with TP, FP, FN or TN |
| `experiment_runs.csv` | Run time of each run |

```powershell
python -m charts --average                              # test-only charts -> charts_out/
python -m charts --mode delete --out charts_delete      # delete-mode charts -> charts_delete/
```

## 4. Delete the clusters (same day)

Remove the test set first so no cloud disks are left behind:
```powershell
python -m testbed reset --context eks
python -m testbed reset --context aks
```
- **EKS:** in the AWS console, delete the node group, then the cluster; check that no test EBS volumes remain.
- **AKS:** `az group delete --name thesis-aks-rg --yes`, then check with `az group list -o table`.

## Summary of results (7-day limit, test-only, identical on EKS and AKS)

| | Kubernetes GC | Base paper tool | Proposed tool |
|---|---|---|---|
| Waste selected (of 10) | 0 | 9 | 9 |
| Needed resources selected in error (of 29) | 0 | 12 | 2 |
| Precision | n/a | 0.43 | 0.82 |
| Recall | 0.00 | 0.90 | 0.90 |
| False-positive rate | 0.00 | 0.41 | 0.07 |

Known limits of the proposed tool: a needed pod with almost no CPU use (quiet web server), work less often than the
10-minute watch, and failed pods (kept on purpose).

## Chart gallery (all results)

All charts are made from the CSV files in this repository with `python -m charts --average`
(test-only) and `python -m charts --average --mode delete --out charts_delete`.

### Figures used in the thesis

| Figure | What it shows | File |
|---|---|---|
| 1 | Research steps | [report_figures/figure_1_research_steps.png](report_figures/figure_1_research_steps.png) |
| 2 | Architecture of the tool | [report_figures/figure_2_architecture.png](report_figures/figure_2_architecture.png) |
| 3 | Outcomes of each cleaner (EKS, 7 days) | [report_figures/figure_3_outcomes_eks_7d.png](report_figures/figure_3_outcomes_eks_7d.png) |
| 4 | Error rates for clear and hard cases (EKS, 7 days) | [report_figures/figure_4_clear_vs_hard_eks_7d.png](report_figures/figure_4_clear_vs_hard_eks_7d.png) |
| 5 | Decision for each test case (EKS, 7 days) | [report_figures/figure_5_test_case_grid_eks_7d.png](report_figures/figure_5_test_case_grid_eks_7d.png) |
| 6 | Errors at each time limit (EKS) | [report_figures/figure_6_time_limits_eks.png](report_figures/figure_6_time_limits_eks.png) |
| 7 | Run time of each cleaner | [report_figures/figure_7_run_time.png](report_figures/figure_7_run_time.png) |
| 8 | Decision for each test case in delete mode (EKS and AKS, 7 days) | [report_figures/figure_8_delete_grid_both_clouds.png](report_figures/figure_8_delete_grid_aks_7d.png) |

### All test-only charts (`charts_out/`)

For each cluster (`eks`, `aks`) and time limit (`3d`, `7d`, `14d`):

- `1_outcomes_<cluster>_<limit>.png` - waste selected, needed resources selected in error, waste not selected
- `2_rates_<cluster>_<limit>.png` - precision, recall, false-positive and false-negative rates
- `3_clear_vs_hard_<cluster>_<limit>.png` - error rates for clear and hard cases
- `7_test_case_grid_<cluster>_<limit>.png` - correct or incorrect decision for every test case
- `4_time_limits_<cluster>.png` - errors at 3, 7 and 14 days
- `5_clouds_<limit>.png` - EKS and AKS side by side
- `6_run_time.png` - average run time of each cleaner

### Delete-mode charts (`charts_delete/`)

The same charts for the delete-mode runs (7-day limit): proposed tool on EKS and AKS, base paper tool on AKS.

### Raw results

- `results-eks-final/` and `results-aks-final/` - decision logs, scores, answer files and run times of each cloud
- `results.csv`, `results_detail.csv`, `experiment_runs.csv`, `decision_log.csv` - combined results used for the charts
