#!/usr/bin/env python3
"""Diagnose, back up, and repair VS Code Codex session history.

Status is read-only. Backup, repair, and restore write only after validation.
Repair and restore create a timestamped backup first. Secrets are not printed.
"""
from __future__ import annotations
import argparse, json, os, shutil, sqlite3
from datetime import datetime, timezone
from pathlib import Path

CODEX = Path(os.environ.get("CODEX_HOME", Path.home()/".codex")).expanduser()
ROLLOUT_DIRS = ("sessions", "archived_sessions")

def stamp(): return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
def unused_path(path):
    if not path.exists(): return path
    for i in range(1,10000):
        candidate=path.with_name(f"{path.name}-{i}")
        if not candidate.exists(): return candidate
    raise RuntimeError(f"无法生成唯一路径：{path}")
def state_databases():
    def version(p):
        try: return int(p.stem.split("_")[-1])
        except ValueError: return -1
    return sorted(CODEX.glob("state_*.sqlite"),key=version,reverse=True)
def read_toml(path):
    try:
        import tomllib
        return tomllib.loads(path.read_text())
    except Exception: return {}
def provider_info():
    cfg = read_toml(CODEX / "config.toml")
    name = cfg.get("model_provider") or "(default/openai)"
    p = cfg.get("model_providers", {}).get(name, {}) if isinstance(cfg.get("model_providers"), dict) else {}
    auth = "unknown"; has_key=False; has_tokens=False
    try:
        a=json.loads((CODEX/"auth.json").read_text())
        has_key=bool(a.get("OPENAI_API_KEY")); has_tokens=bool(a.get("tokens"))
    except Exception: pass
    preferred=str(cfg.get("preferred_auth_method", "")).lower()
    if "api" in preferred and "key" in preferred: auth="api-key"
    elif "oauth" in preferred or "chatgpt" in preferred: auth="oauth"
    elif has_key: auth="api-key"
    elif has_tokens: auth="oauth"
    if os.environ.get("OPENAI_API_KEY"): auth += "+env-api-key"
    base=p.get("base_url", "https://api.openai.com/v1")
    kind=("official-oauth" if auth.startswith("oauth") else "official-api-key") if "api.openai.com" in base else "third-party-api-provider"
    return {"provider":name, "provider_kind":kind, "base_url":base,
            "wire_api":p.get("wire_api", "responses"), "auth":auth,
            "preferred_auth_method":cfg.get("preferred_auth_method"),
            "response_storage_disabled":bool(cfg.get("disable_response_storage", False))}
def db_info(path):
    out={"path":str(path),"exists":path.exists()}
    if not path.exists(): return out
    errors=[]
    for immutable in (False,True):
        c=None
        try:
            suffix="&immutable=1" if immutable else ""
            c=sqlite3.connect(f"file:{path}?mode=ro{suffix}",uri=True,timeout=2)
            result={"integrity":c.execute("pragma integrity_check").fetchone()[0]}
            result["tables"]=[r[0] for r in c.execute("select name from sqlite_master where type='table' order by name")]
            for t in ("threads","thread_dynamic_tools","thread_goals"):
                if t in result["tables"]: result[t+"_count"]=c.execute(f'select count(*) from "{t}"').fetchone()[0]
            if "threads" in result["tables"]:
                result["visible_threads"]=c.execute("select count(*) from threads where archived=0 and preview<>''").fetchone()[0]
                result["providers"]={str(k):v for k,v in c.execute("select model_provider,count(*) from threads group by model_provider")}
            out.update(result)
            if immutable: out["read_mode"]="immutable-fallback"
            break
        except Exception as e: errors.append(str(e))
        finally:
            if c is not None: c.close()
    else: out["error"]="; fallback: ".join(errors)
    return out
def report():
    states=state_databases()
    print(json.dumps({"codex_home":str(CODEX),"provider":provider_info(),
      "active_state_database":str(states[0]) if states else None,
      "files":{n:(CODEX/n).exists() for n in ("config.toml","auth.json","history.jsonl","session_index.jsonl")},
      "databases":[db_info(p) for p in states+sorted(CODEX.glob("logs_*.sqlite"))+sorted(CODEX.glob("goals_*.sqlite"))+sorted(CODEX.glob("memories_*.sqlite"))]}, indent=2, ensure_ascii=False))
def backup(dest=None):
    if not CODEX.is_dir():
        raise SystemExit(f"Codex 数据目录不存在：{CODEX}")
    dest=Path(dest) if dest else unused_path(CODEX/"backups"/f"codex-session-{stamp()}")
    dest.mkdir(parents=True,exist_ok=False); dest.chmod(0o700)
    try:
        names={"config.toml","auth.json","history.jsonl","session_index.jsonl","installation_id"}
        for pat in ("state_*.sqlite","logs_*.sqlite","goals_*.sqlite","memories_*.sqlite"):
            names.update(p.name for p in CODEX.glob(pat))
        files=[n for n in names if (CODEX/n).is_file()]
        rollout_dirs=[name for name in ROLLOUT_DIRS if (CODEX/name).is_dir()]
        if not files and not rollout_dirs:
            raise SystemExit(f"Codex 数据目录中未发现可备份的会话数据：{CODEX}")
        for n in names:
            src=CODEX/n
            if not src.is_file(): continue
            if src.suffix==".sqlite":
                source=target=None
                try:
                    source=sqlite3.connect(f"file:{src}?mode=ro",uri=True,timeout=10)
                    target=sqlite3.connect(dest/n); source.backup(target)
                finally:
                    if target is not None: target.close()
                    if source is not None: source.close()
                shutil.copymode(src,dest/n)
            else: shutil.copy2(src,dest/n)
        for name in rollout_dirs:
            shutil.copytree(CODEX/name,dest/name)
        (dest/"manifest.json").write_text(json.dumps({"format_version":3,"created":stamp(),"source":str(CODEX)},indent=2))
        validate_backup(dest)
    except Exception:
        shutil.rmtree(dest,ignore_errors=True)
        raise
    return dest

def validate_backup(src):
    errors=[]; checked={"databases":0,"session_files":0}
    for p in src.glob("*.sqlite"):
        try:
            con=sqlite3.connect(f"file:{p}?immutable=1",uri=True)
            result=con.execute("pragma integrity_check").fetchone()[0]; con.close()
            if result!="ok": errors.append(f"{p.name}: integrity_check={result}")
            checked["databases"]+=1
        except Exception as e: errors.append(f"{p.name}: {e}")
    for name in ROLLOUT_DIRS:
        rollout_root=src/name
        if not rollout_root.is_dir(): continue
        for p in rollout_root.rglob("*.jsonl"):
            line_no=0
            try:
                with p.open("rb") as f:
                    for line_no,line in enumerate(f,1):
                        if line.strip(): json.loads(line)
                checked["session_files"]+=1
            except Exception as e: errors.append(f"{p.relative_to(src)}:{line_no}: {e}")
    if errors: raise SystemExit("备份验证失败，未执行恢复：\n- "+"\n- ".join(errors[:20]))
    return checked

def append_safe_copy(src, dst):
    """Restore an append-only rollout without truncating a newer local tail."""
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, dst)
        return "copied"
    old=src.read_bytes(); current=dst.read_bytes()
    if current == old or current.startswith(old): return "preserved"
    if old.startswith(current): shutil.copy2(src,dst); return "extended"
    # Neither file is a prefix of the other. Keep both rather than destroying
    # a valid branch; Codex continues to use the current rollout path.
    conflict=unused_path(dst.with_name(dst.name+f".restored-{stamp()}"))
    shutil.copy2(src,conflict)
    return "conflict"

def merge_rollouts(src, destination):
    counts={"copied":0,"preserved":0,"extended":0,"conflict":0}
    if not src.is_dir(): return counts
    for p in src.rglob("*"):
        if p.is_file(): counts[append_safe_copy(p,CODEX/destination/p.relative_to(src))]+=1
    return counts

def merge_database(src, dst, tables):
    """Insert missing rows; for Goal rows, keep whichever version is newer."""
    if not src.exists(): return {}
    if not dst.exists(): shutil.copy2(src,dst); return {"database":"copied"}
    con=sqlite3.connect(dst); result={}
    try:
        con.execute("begin immediate")
        con.execute("attach database ? as restored",(str(src),))
        local_tables={r[0] for r in con.execute("select name from main.sqlite_master where type='table'")}
        remote_tables={r[0] for r in con.execute("select name from restored.sqlite_master where type='table'")}
        for table in tables:
            if table not in local_tables or table not in remote_tables: continue
            local_cols=[r[1] for r in con.execute(f'pragma main.table_info("{table}")')]
            remote_cols={r[1] for r in con.execute(f'pragma restored.table_info("{table}")')}
            cols=[c for c in local_cols if c in remote_cols]
            if not cols: continue
            qcols=",".join('"'+c.replace('"','""')+'"' for c in cols)
            before=con.total_changes
            con.execute(f'insert or ignore into main."{table}" ({qcols}) select {qcols} from restored."{table}"')
            inserted=con.total_changes-before; updated=0
            if table=="thread_goals" and "thread_id" in cols and "updated_at_ms" in cols:
                updates=[c for c in cols if c!="thread_id"]
                sets=",".join(f'"{c}"=(select r."{c}" from restored."{table}" r where r.thread_id=main."{table}".thread_id)' for c in updates)
                before=con.total_changes
                con.execute(f'update main."{table}" set {sets} where exists (select 1 from restored."{table}" r where r.thread_id=main."{table}".thread_id and r.updated_at_ms>main."{table}".updated_at_ms)')
                updated=con.total_changes-before
            result[table]={"inserted":inserted,"updated_from_newer_backup":updated}
        result["integrity"]=con.execute("pragma integrity_check").fetchone()[0]
        if result["integrity"]!="ok": raise RuntimeError(f"数据库合并后完整性检查失败：{result['integrity']}")
        con.commit()
    except Exception:
        con.rollback(); raise
    finally: con.close()
    return result

def exact_restore(src):
    """Restore one coherent snapshot, replacing (not mixing) session trees."""
    for name in ROLLOUT_DIRS:
        rollout_src=src/name
        if not rollout_src.is_dir(): continue
        staged=unused_path(CODEX/f"{name}.restore-{stamp()}")
        shutil.copytree(rollout_src,staged)
        current=CODEX/name; retired=unused_path(CODEX/f"{name}.pre-restore-{stamp()}")
        moved=False
        try:
            if current.exists(): os.replace(current,retired); moved=True
            os.replace(staged,current)
        except Exception:
            if moved and not current.exists() and retired.exists(): os.replace(retired,current)
            if staged.exists(): shutil.rmtree(staged,ignore_errors=True)
            raise
        # Keep the displaced tree until the user verifies the exact restore.
        # The pre-restore backup also contains it, but this local rename makes
        # recovery possible even if a later file replacement fails.
    for p in src.iterdir():
        if p.name in {"manifest.json","sessions"} or not p.is_file(): continue
        tmp=CODEX/(p.name+".restore-tmp"); shutil.copy2(p,tmp); os.replace(tmp,CODEX/p.name)
        if p.suffix==".sqlite":
            for suffix in ("-wal","-shm"):
                sidecar=CODEX/(p.name+suffix)
                if sidecar.exists(): sidecar.unlink()

def stage_rollout_provider(path, provider):
    staged=unused_path(path.with_name(path.name+".provider-migrate-tmp"))
    found=False
    try:
        with path.open("rb") as source, staged.open("wb") as target:
            for line in source:
                if not found:
                    try:
                        record=json.loads(line)
                    except json.JSONDecodeError:
                        record=None
                    if isinstance(record, dict) and record.get("type")=="session_meta":
                        payload=record.get("payload")
                        if not isinstance(payload, dict):
                            raise RuntimeError(f"session_meta 缺少 payload：{path}")
                        payload["model_provider"]=provider
                        newline=b"\r\n" if line.endswith(b"\r\n") else b"\n" if line.endswith(b"\n") else b""
                        target.write(json.dumps(record,ensure_ascii=False,separators=(",", ":")).encode()+newline)
                        found=True
                        continue
                target.write(line)
        if not found: raise RuntimeError(f"rollout 中未找到 session_meta：{path}")
        shutil.copymode(path,staged)
        return staged
    except Exception:
        if staged.exists(): staged.unlink()
        raise

def deep_migrate_rollouts(con, backup_dir, provider):
    rows=con.execute("select id, rollout_path from threads where model_provider<>?",(provider,)).fetchall()
    rollout_roots=[(name,(CODEX/name).resolve()) for name in ROLLOUT_DIRS]
    staged=[]
    try:
        for thread_id, rollout_path in rows:
            if not rollout_path: raise RuntimeError(f"线程 {thread_id} 没有关联 rollout_path")
            path=Path(rollout_path).expanduser().resolve()
            location=None
            for root_name,root in rollout_roots:
                try:
                    location=(root_name,path.relative_to(root)); break
                except ValueError: pass
            if location is None:
                allowed="、".join(str(root) for _,root in rollout_roots)
                raise RuntimeError(f"线程 {thread_id} 的 rollout 不在允许的会话目录（{allowed}）：{path}")
            root_name,relative=location
            snapshot=backup_dir/root_name/relative
            if not path.is_file() or not snapshot.is_file():
                raise RuntimeError(f"线程 {thread_id} 的 rollout 或备份不存在：{path}")
            staged.append((path,snapshot,stage_rollout_provider(path,provider)))
        return staged
    except Exception:
        for _,_,tmp in staged:
            if tmp.exists(): tmp.unlink()
        raise

def repair(migrate_provider=False, deep_migrate=False, confirmed=False):
    if not confirmed: raise SystemExit("修复会更新当前状态库。请先完全退出 VS Code/Codex，再附加 --yes。")
    states=state_databases()
    if not states: raise SystemExit("未找到 state_*.sqlite")
    db=states[0]
    probe=sqlite3.connect(f"file:{db}?mode=ro",uri=True)
    tables={r[0] for r in probe.execute("select name from sqlite_master where type='table'")}
    probe.close()
    if "threads" not in tables: raise SystemExit(f"状态库缺少 threads 表：{db}")
    b=backup(); con=sqlite3.connect(db); fixed=changed_provider=0; replaced=[]; staged=[]
    current=provider_info()["provider"]
    if current=="(default/openai)": current="openai"
    try:
        con.execute("begin immediate")
        cols={r[1] for r in con.execute("pragma table_info(threads)")}
        if {"preview","first_user_message"} <= cols:
            cur=con.execute("update threads set preview=first_user_message where preview='' and first_user_message<>''")
            fixed+=cur.rowcount
        if {"recency_at","updated_at"} <= cols:
            con.execute("update threads set recency_at=updated_at where recency_at=0")
        if {"recency_at_ms","updated_at_ms","updated_at"} <= cols:
            con.execute("update threads set recency_at_ms=coalesce(nullif(updated_at_ms,0),updated_at*1000) where recency_at_ms=0")
        # Provider is provenance used when resuming a thread. Rewriting it can
        # make an old OAuth/API thread use an incompatible backend, so this is
        # an explicit opt-in operation rather than part of normal index repair.
        if (migrate_provider or deep_migrate) and "model_provider" in cols:
            if deep_migrate:
                staged=deep_migrate_rollouts(con,b,current)
                for path,snapshot,tmp in staged:
                    os.replace(tmp,path); replaced.append((path,snapshot))
            cur=con.execute("update threads set model_provider=? where model_provider<>?",(current,current))
            changed_provider=cur.rowcount
        check=con.execute("pragma integrity_check").fetchone()[0]
        if check!="ok": raise RuntimeError(f"状态库完整性检查失败：{check}")
        con.commit()
    except Exception:
        for path,snapshot in reversed(replaced):
            shutil.copy2(snapshot,path)
        for _,_,tmp in staged:
            if tmp.exists(): tmp.unlink()
        con.rollback(); raise
    finally: con.close()
    for _,_,tmp in staged:
        if tmp.exists(): tmp.unlink()
    migration=f"，深层迁移到当前 Provider ({current}) {changed_provider} 条并更新 rollout" if deep_migrate else f"，迁移到当前 Provider ({current}) {changed_provider} 条" if migrate_provider else "，保留原 Provider 关联"
    print(f"Backup: {b}\n修复完成：状态库 {db.name}，补全可见索引 {fixed} 条{migration}，完整性 {check}。\n请完全退出并重启 VS Code 后检查 Codex 历史。")
def restore(src, confirmed=False, mode="merge"):
    if not confirmed: raise SystemExit("恢复会覆盖当前状态库。请先完全退出 VS Code/Codex，再附加 --yes。")
    src=Path(src).expanduser().resolve()
    if not src.is_dir() or not (src/"manifest.json").is_file(): raise SystemExit(f"无效备份目录：{src}")
    checked=validate_backup(src)
    recovery=backup()
    if mode=="exact":
        exact_restore(src); print(f"已精确回滚 {src}（验证 {checked}）。恢复前状态保存在 {recovery}"); return
    rollouts={name:merge_rollouts(src/name,name) for name in ROLLOUT_DIRS if (src/name).is_dir()}
    dbs={}
    for p in src.glob("state_*.sqlite"):
        dbs[p.name]=merge_database(p,CODEX/p.name,("threads","thread_dynamic_tools","thread_spawn_edges"))
    for p in src.glob("goals_*.sqlite"):
        dbs[p.name]=merge_database(p,CODEX/p.name,("thread_goals","thread_goal_continuation_deferrals"))
    result={"mode":"merge","source":str(src),"validated":checked,"pre_restore_backup":str(recovery),
            "sessions":rollouts.get("sessions",{}),"databases":dbs}
    if "archived_sessions" in rollouts: result["archived_sessions"]=rollouts["archived_sessions"]
    print(json.dumps(result,ensure_ascii=False,indent=2))
def main():
    ap=argparse.ArgumentParser(description=__doc__); sub=ap.add_subparsers(dest="cmd",required=True)
    sub.add_parser("status",help="识别 Provider、认证方式和状态库")
    sub.add_parser("backup",help="创建完整会话备份")
    p=sub.add_parser("repair",help="自动备份后修复会话可见索引")
    group=p.add_mutually_exclusive_group()
    group.add_argument("--migrate-provider",action="store_true",help="高风险：只把状态库中的旧线程关联到当前 Provider")
    group.add_argument("--deep-migrate-provider",action="store_true",help="更高风险：同时更新状态库和 rollout 的 session_meta Provider")
    group.add_argument("--keep-provider",action="store_true",help=argparse.SUPPRESS)
    p.add_argument("--yes",action="store_true",help="确认已退出所有 VS Code/Codex 进程")
    r=sub.add_parser("restore",help="从备份目录恢复（须先退出 VS Code/Codex）"); r.add_argument("directory"); r.add_argument("--yes",action="store_true")
    r.add_argument("--mode",choices=("merge","exact"),default="merge",help="merge 保留较新的 Goal/会话尾部（默认）；exact 精确回滚整个快照")
    a=ap.parse_args()
    if a.cmd=="status": report()
    elif a.cmd=="backup": print(backup())
    elif a.cmd=="repair": repair(a.migrate_provider,a.deep_migrate_provider,a.yes)
    else: restore(a.directory,a.yes,a.mode)
if __name__=="__main__": main()
