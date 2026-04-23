#!/usr/bin/env python3
"""
slurm_stats.py — Genera un JSON con estadísticas del clúster Slurm
para ser consumido por el dashboard web.

Uso:
    python3 slurm_stats.py > /var/www/html/data/stats.json
    python3 slurm_stats.py --days 30 --output /ruta/stats.json

Cron recomendado (cada hora):
    0 * * * * /usr/bin/python3 /opt/slurm-dashboard/slurm_stats.py \
              --output /var/www/html/data/stats.json
"""

import subprocess
import json
import argparse
import sys
from datetime import datetime, timedelta
from collections import defaultdict


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run(cmd: list[str]) -> list[str]:
    """Ejecuta un comando y devuelve las líneas de salida (sin vacías)."""
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=True
        )
        return [l for l in result.stdout.splitlines() if l.strip()]
    except subprocess.CalledProcessError as e:
        print(f"[WARN] Error ejecutando {' '.join(cmd)}: {e.stderr.strip()}", file=sys.stderr)
        return []


def start_date(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Recolectores de datos
# ---------------------------------------------------------------------------

def get_cluster_utilization(days: int) -> dict:
    lines = run([
        "sreport", "cluster", "utilization",
        f"start={start_date(days)}", "end=now",
        "--noheader", "-P"          # sin -t hours
    ])
    result = {}
    for line in lines:
        parts = line.split("|")
        if len(parts) >= 6:
            try:
                allocated = float(parts[1] or 0) / 60   # minutos → horas
                down      = float(parts[2] or 0) / 60
                idle      = float(parts[3] or 0) / 60
                reserved  = float(parts[4] or 0) / 60
                total     = float(parts[6] or 0) / 60
                result = {
                    "cluster":         parts[0],
                    "allocated_hours": round(allocated, 1),
                    "down_hours":      round(down, 1),
                    "idle_hours":      round(idle, 1),
                    "reserved_hours":  round(reserved, 1),
                    "total_hours":     round(total, 1),
                    "utilization_pct": round(allocated / total * 100, 2) if total > 0 else 0,
                }
            except (ValueError, IndexError):
                pass
    return result

def get_top_users(days: int, limit: int = 20) -> list[dict]:
    """Top usuarios por CPU-horas consumidas."""
    lines = run([
        "sreport", "user", "top",
        f"start={start_date(days)}", "end=now",
        "-t", "hours", "--noheader", "-P",
    ])
    users = []
    for line in lines:
        parts = line.split("|")
        if len(parts) >= 5:
            try:
                users.append({
                    "cluster":    parts[0],
                    "login":      parts[1],
                    "account":    parts[3],
                    "cpu_hours":  float(parts[4] or 0),
                    "energy_kwh": float(parts[5] or 0) if len(parts) > 4 else 0,
                })
            except ValueError:
                pass
    return sorted(users, key=lambda x: x["cpu_hours"], reverse=True)


def get_account_usage(days: int) -> list[dict]:
    """Uso por cuenta/proyecto."""
    lines = run([
        "sreport", "cluster", "AccountUtilizationByUser",
        f"start={start_date(days)}", "end=now",
        "-t", "hours", "--noheader", "-P"
    ])
    accounts = []
    for line in lines:
        parts = line.split("|")
        if len(parts) >= 4:
            try:
                accounts.append({
                    "cluster":   parts[0],
                    "account":   parts[1],
		    "user":parts[2],
                    "cpu_hours": float(parts[4] or 0),
                })
            except ValueError:
                pass
    return sorted(accounts, key=lambda x: x["cpu_hours"], reverse=True)


def get_job_stats(days: int) -> dict:
    lines = run([
        "sacct",
        f"--starttime={start_date(days)}",
        "--endtime=now",
        "--format=User,State,CPUTimeRAW,MaxRSS,Elapsed,Partition",
        "--parsable2", "--noheader", "--allusers",
    ])

    total = 0
    states = defaultdict(int)
    cpu_seconds = 0
    memory_mb_list = []
    elapsed_seconds = 0
    partitions = defaultdict(int)
    user_jobs = defaultdict(int)

    for line in lines:
        parts = line.split("|")
        if len(parts) < 6:
            continue
        user, state, cputime_raw, maxrss, elapsed, partition = parts[:6]

        is_step = "." in user or user == ""  # líneas de step no tienen user

        if not is_step:
            # Contabilizar jobs, estados, CPU y tiempo solo en el job padre
            total += 1
            state_clean = state.split(" ")[0]
            states[state_clean] += 1
            user_jobs[user] += 1
            if partition:
                partitions[partition] += 1
            try:
                cpu_seconds += int(cputime_raw)
            except ValueError:
                pass
            try:
                elapsed_seconds += parse_elapsed(elapsed)
            except Exception:
                pass
        else:
            # Recoger MaxRSS SOLO de los steps (aquí es donde vive el dato)
            if maxrss:
                try:
                    val = maxrss.strip()
                    if val.endswith("K"):
                        mem = float(val[:-1]) / 1024
                    elif val.endswith("M"):
                        mem = float(val[:-1])
                    elif val.endswith("G"):
                        mem = float(val[:-1]) * 1024
                    else:
                        mem = float(val) / 1024  # sin sufijo → KB
                    if mem > 0:
                        memory_mb_list.append(mem)
                except ValueError:
                    pass

        # MaxRSS puede ser vacío para jobs que no corrieron
        if maxrss:
            try:
                mem = float(maxrss.replace("M", "").replace("K", "").strip())
                if "K" in maxrss:
                    mem /= 1024
                memory_mb_list.append(mem)
            except ValueError:
                pass

        # Elapsed: HH:MM:SS o D-HH:MM:SS
        try:
            elapsed_seconds += parse_elapsed(elapsed)
        except Exception:
            pass

    avg_mem = round(sum(memory_mb_list) / len(memory_mb_list), 1) if memory_mb_list else 0
    avg_elapsed = round(elapsed_seconds / total, 0) if total > 0 else 0

    return {
        "total_jobs":          total,
        "states":              dict(states),
        "total_cpu_hours":     round(cpu_seconds / 3600, 1),
        "avg_memory_mb":       avg_mem,
        "avg_elapsed_seconds": avg_elapsed,
        "jobs_per_partition":  dict(partitions),
        "top_users_by_jobs":   sorted(
            [{"user": u, "jobs": c} for u, c in user_jobs.items()],
            key=lambda x: x["jobs"], reverse=True
        )[:20],
    }


def get_daily_usage(days: int) -> list[dict]:
    lines = run([
        "sacct",
        f"--starttime={start_date(days)}",
        "--endtime=now",
        "--format=JobID,Start,CPUTimeRAW,State",
        "--parsable2", "--noheader", "--allusers"
    ])

    daily: dict[str, dict] = defaultdict(lambda: {"jobs": 0, "cpu_hours": 0.0})
    for line in lines:
        parts = line.split("|")
        if len(parts) < 4:
            continue
        jobid, start, cputime_raw, state = parts[:4]

        # Descartar steps (tienen punto: 123.batch, 123.0, etc.)
        if "." in jobid or not jobid.strip():
            continue
        # Descartar jobs sin fecha de inicio real
        if not start or start == "Unknown" or start == "None":
            continue

        try:
            day = start[:10]  # YYYY-MM-DD
            daily[day]["jobs"] += 1
            daily[day]["cpu_hours"] += int(cputime_raw) / 3600
        except (ValueError, IndexError):
            pass

    return sorted(
        [{"date": d, **v, "cpu_hours": round(v["cpu_hours"], 1)}
         for d, v in daily.items()],
        key=lambda x: x["date"]
    )

def get_node_status() -> list[dict]:
    """Estado actual de los nodos (sinfo)."""
    lines = run([
        "sinfo",
        "-o", "%n|%T|%C|%m|%P",
        "--noheader"
    ])
    nodes = []
    listnames = []
    for line in lines:
        parts = line.split("|")
        if len(parts) < 5:
            continue
        name, state, cpus_str, mem, partition = parts[:5]
        # cpus_str: allocated/idle/other/total
        try:
            cpu_parts = cpus_str.split("/")
            if not name in listnames:
                nodes.append({
                   "name":      name,
                   "state":     state,
                   "partition": partition,
                   "cpus": {
                       "allocated": int(cpu_parts[0]),
                       "idle":      int(cpu_parts[1]),
                       "other":     int(cpu_parts[2]),
                       "total":     int(cpu_parts[3]),
                 },
                "memory_mb": int(mem) if mem.isdigit() else 0,
                })
                listnames.append(name)
        except (ValueError, IndexError):
            pass
    return nodes


def get_fairshare() -> list[dict]:
    """Fairshare por usuario (sshare)."""
    lines = run([
        "sshare", "-a",
        "-o", "Account,User,RawUsage,NormUsage,FairShare",
        "--noheader", "-P"
    ])
    rows = []
    for line in lines:
        parts = line.split("|")
        if len(parts) < 5:
            continue
        account, user, raw_usage, norm_usage, fairshare = parts[:5]
        if not user.strip():
            continue
        try:
            rows.append({
                "account":    account.strip(),
                "user":       user.strip(),
                "raw_usage":  int(raw_usage or 0),
                "norm_usage": float(norm_usage or 0),
                "fairshare":  float(fairshare or 0),
            })
        except ValueError:
            pass
    return sorted(rows, key=lambda x: x["raw_usage"], reverse=True)[:30]


# ---------------------------------------------------------------------------
# Nuevos recolectores: top jobs por CPU, RAM, GPU y billing
# ---------------------------------------------------------------------------

def parse_rss(value: str) -> float:
    """Convierte MaxRSS con sufijo (K/M/G) a MB."""
    if not value:
        return 0.0
    v = value.strip()
    try:
        if v.endswith("G"):
            return float(v[:-1]) * 1024
        elif v.endswith("M"):
            return float(v[:-1])
        elif v.endswith("K"):
            return float(v[:-1]) / 1024
        else:
            return float(v) / 1024   # sin sufijo → KB
    except ValueError:
        return 0.0


def get_top_jobs_by_cpu(days: int, limit: int = 15) -> list[dict]:
    """
    Jobs que más CPU han consumido (TotalCPU = tiempo de CPU real acumulado).
    Excluye steps (JobID con punto) y jobs sin tiempo.
    """
    lines = run([
        "sacct",
        f"--starttime={start_date(days)}",
        "--endtime=now",
        "--format=JobID,User,JobName,TotalCPU,Elapsed,AllocCPUs",
        "--parsable2", "--noheader", "--allusers",
    ])

    jobs = []
    for line in lines:
        parts = line.split("|")
        if len(parts) < 6:
            continue
        jobid, user, jobname, totalcpu, elapsed, alloccpus = parts[:6]
        if "." in jobid or not user:   # descartar steps
            continue
        try:
            cpu_secs = parse_elapsed(totalcpu)
            if cpu_secs == 0:
                continue
            jobs.append({
                "jobid":      jobid,
                "user":       user,
                "jobname":    jobname,
                "cpu_hours":  round(cpu_secs / 3600, 2),
                "elapsed":    elapsed,
                "alloc_cpus": int(alloccpus or 0),
            })
        except Exception:
            pass

    return sorted(jobs, key=lambda x: x["cpu_hours"], reverse=True)[:limit]


def get_top_jobs_by_ram(days: int, limit: int = 15) -> list[dict]:
    """
    Jobs que más RAM han consumido (MaxRSS máximo entre sus steps).
    Agrupa por JobID padre y toma el máximo de los steps.
    """
    lines = run([
        "sacct",
        f"--starttime={start_date(days)}",
        "--endtime=now",
        "--format=JobID,User,JobName,MaxRSS,Elapsed,NNodes",
        "--parsable2", "--noheader", "--allusers",
    ])

    # acumular MaxRSS por job padre
    job_meta: dict[str, dict] = {}
    job_rss:  dict[str, float] = {}

    for line in lines:
        parts = line.split("|")
        if len(parts) < 6:
            continue
        jobid, user, jobname, maxrss, elapsed, nnodes = parts[:6]

        if "." in jobid:
            # es un step → RSS real
            parent = jobid.split(".")[0]
            rss = parse_rss(maxrss)
            if rss > job_rss.get(parent, 0):
                job_rss[parent] = rss
        else:
            # job padre → guardar metadatos
            if user:
                job_meta[jobid] = {
                    "jobid":   jobid,
                    "user":    user,
                    "jobname": jobname,
                    "elapsed": elapsed,
                    "nnodes":  int(nnodes or 1),
                }

    jobs = []
    for jid, meta in job_meta.items():
        rss = job_rss.get(jid, 0)
        if rss > 0:
            jobs.append({**meta, "max_rss_mb": round(rss, 1)})

    return sorted(jobs, key=lambda x: x["max_rss_mb"], reverse=True)[:limit]


def get_top_users_by_gpu(days: int, limit: int = 15) -> list[dict]:
    """
    Top usuarios por GPU-horas (TRES gres/gpu via sreport).
    Devuelve lista vacía si el clúster no tiene GPUs configuradas.
    """
    lines = run([
        "sreport", "user", "TopUsage",
        f"Start={start_date(days)}", "End=now",
        "--tres=gres/gpu",
        "-t", "hours", "--noheader", "-P",
    ])

    users = []
    for line in lines:
        parts = line.split("|")
        if len(parts) < 4:
            continue
        try:
            users.append({
                "cluster":    parts[0],
                "login":      parts[2],
                "account":    parts[3],
                "gpu_hours":  float(parts[5] or 0),
            })
        except ValueError:
            pass

    return [u for u in users if u["gpu_hours"] > 0]


def get_top_users_by_billing(days: int, limit: int = 15) -> list[dict]:
    """
    Top usuarios por billing (TRES billing via sreport).
    Útil en clústeres con tarifas diferenciadas por recurso.
    """
    lines = run([
        "sreport", "user", "TopUsage",
        f"Start={start_date(days)}", "End=now",
        "--tres=billing",
        "-t", "hours", "--noheader", "-P",
    ])

    users = []
    for line in lines:
        parts = line.split("|")
        if len(parts) < 4:
            continue
        try:
            users.append({
                "cluster":       parts[0],
                "login":         parts[2],
                "account":       parts[3],
                "billing_hours": float(parts[5] or 0),
            })
        except ValueError:
            pass

    return [u for u in users if u["billing_hours"] > 0]


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def parse_elapsed(s: str) -> int:
    """Convierte HH:MM:SS o D-HH:MM:SS en segundos."""
    s = s.strip()
    days = 0
    if "-" in s:
        d, s = s.split("-", 1)
        days = int(d)
    parts = s.split(":")
    parts = [int(p) for p in parts]
    if len(parts) == 3:
        h, m, sec = parts
    elif len(parts) == 2:
        h, m, sec = 0, parts[0], parts[1]
    else:
        return 0
    return days * 86400 + h * 3600 + m * 60 + sec


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Genera JSON de estadísticas Slurm")
    parser.add_argument("--days",   type=int,  default=30,  help="Ventana de días (default: 30)")
    parser.add_argument("--output", type=str,  default="-", help="Fichero de salida (default: stdout)")
    args = parser.parse_args()

    print(f"[INFO] Recopilando estadísticas de los últimos {args.days} días...", file=sys.stderr)

    data = {
        "generated_at":     datetime.now().isoformat(),
        "period_days":       args.days,
        "cluster_utilization": get_cluster_utilization(args.days),
        "top_users":           get_top_users(args.days),
        "account_usage":       get_account_usage(args.days),
        "job_stats":           get_job_stats(args.days),
        "daily_usage":         get_daily_usage(args.days),
        "node_status":         get_node_status(),
        "fairshare":           get_fairshare(),
        "top_jobs_cpu":        get_top_jobs_by_cpu(args.days),
        "top_jobs_ram":        get_top_jobs_by_ram(args.days),
        "top_users_gpu":       get_top_users_by_gpu(args.days),
        "top_users_billing":   get_top_users_by_billing(args.days),
    }

    output = json.dumps(data, indent=2, ensure_ascii=False)

    if args.output == "-":
        print(output)
    else:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output)
        print(f"[INFO] JSON escrito en {args.output}", file=sys.stderr)


if __name__ == "__main__":
    main()
