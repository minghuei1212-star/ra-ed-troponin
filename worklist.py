"""Offline review of eligible pre-index notes. Uses Tk and local SQLite."""
import argparse
import csv
import hashlib
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


DECISIONS = {
    "supported": "支持本人既往 RA",
    "explicit_negative": "病歷明確否認或排除本人 RA",
    "no_mention": "查閱後未見本人 RA 病史",
    "indeterminate": "證據矛盾或語意不確定",
    "insufficient_source": "摘要缺漏，無法判讀",
}
EXPORT_COLUMNS = ("case_key", "reviewer", "decision", "evidence_note_id", "reason",
                  "reviewed_utc", "attested", "revision")


def valid_component(s):
    return bool(s and s not in (".", "..") and not any(c in s for c in "/\\:"))


class Worklist:
    def __init__(self, folder):
        self.folder = folder.resolve()
        with (self.folder / "review_cases.csv").open(encoding="utf-8-sig", newline="") as f:
            self.counts = {}
            for row in csv.DictReader(f):
                key = row["case_key"]
                if key in self.counts or not valid_component(key):
                    raise ValueError("case_key must be unique and a valid filename component")
                self.counts[key] = int(row["n_notes"])
                if self.counts[key] < 0:
                    raise ValueError("Invalid note count")
        self.keys = sorted(self.counts, key=lambda k: hashlib.sha256(
            ("GO16-RA-review-order-v1/" + k).encode()).digest())
        self.note_files = {}
        for key in self.keys:
            case_dir = self.folder / "notes" / key
            self.note_files[key] = sorted(case_dir.glob("*.txt")) if case_dir.is_dir() else []
        self.display = {k: f"{i:03d}" for i, k in enumerate(self.keys, 1)}

    def open_db(self):
        con = sqlite3.connect(self.folder / "human_reviews.sqlite3", timeout=10)
        con.row_factory = sqlite3.Row
        with con:
            con.execute("""CREATE TABLE IF NOT EXISTS decisions(
                case_key TEXT NOT NULL, reviewer TEXT NOT NULL, decision TEXT NOT NULL,
                evidence_note_id TEXT NOT NULL, reason TEXT NOT NULL, reviewed_utc TEXT NOT NULL,
                attested INTEGER NOT NULL, revision INTEGER NOT NULL,
                PRIMARY KEY(case_key,reviewer,revision))""")
        return con

    def latest(self, con, reviewer):
        rows = con.execute("""SELECT d.* FROM decisions d JOIN (
            SELECT case_key, MAX(revision) AS rev FROM decisions WHERE reviewer=? GROUP BY case_key
        ) l ON d.case_key=l.case_key AND d.revision=l.rev WHERE reviewer=?""", (reviewer, reviewer))
        return {r["case_key"]: dict(r) for r in rows if r["case_key"] in self.counts}

    def save(self, con, key, reviewer, decision, note_id, reason, attested, previous_revision):
        if not reviewer.strip() or decision not in DECISIONS or not reason.strip() or not attested:
            raise ValueError("請填審閱者、判定及依據，並勾選已親自查閱。")
        files = self.note_files[key]
        if note_id and note_id not in {p.stem for p in files}:
            raise ValueError("所選證據摘要不屬於這一例。")
        if decision in {"supported", "explicit_negative"} and not note_id:
            raise ValueError("支持或明確否認 RA 請指定證據所在摘要。")
        if decision == "no_mention" and (not files or self.counts[key] != len(files)):
            raise ValueError("有摘要缺漏，請選擇「摘要缺漏」或記錄可確認的證據。")
        with con:
            con.execute("BEGIN IMMEDIATE")
            last = con.execute("SELECT max(revision) FROM decisions WHERE case_key=? AND reviewer=?",
                               (key, reviewer)).fetchone()[0] or 0
            if previous_revision != last:
                raise ValueError("同一審閱者在其他視窗已更新此例，請重開以讀取新版本。")
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            con.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?)",
                        (key, reviewer, decision, note_id, reason.strip(), stamp, 1, last + 1))

    def export(self, con, reviewer, dest):
        if not reviewer.strip():
            raise ValueError("請指定審閱者。")
        latest = self.latest(con, reviewer)
        temp = dest.with_name(dest.name + ".part")
        with temp.open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=EXPORT_COLUMNS)
            writer.writeheader()
            for k in self.keys:
                row = latest.get(k)
                if row is None:
                    row = dict.fromkeys(EXPORT_COLUMNS, "")
                    row.update(case_key=k, reviewer=reviewer, decision="pending", attested=0, revision=0)
                writer.writerow(row)
        os.replace(temp, dest)


def launch(w, con, reviewer):
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
    root = tk.Tk()
    root.title("到院前 RA 病史人工覆核")
    root.geometry("1120x790")
    if not reviewer:
        reviewer = simpledialog.askstring("開始或繼續覆核", "審閱者姓名或代碼（請每次使用同一字串）", parent=root)
    if not reviewer or not reviewer.strip():
        root.destroy()
        return
    reviewer = reviewer.strip()
    saved = w.latest(con, reviewer)
    state = {"key": None, "visible": [], "paths": [], "revision": 0, "loading": False}
    pick = tk.StringVar(value="全部")
    counter = tk.StringVar()
    note_pick, choice, heading = tk.StringVar(), tk.StringVar(), tk.StringVar()
    evidence = tk.StringVar()
    attested = tk.BooleanVar()
    query = tk.StringVar()
    top = ttk.Frame(root, padding=(12, 8))
    top.pack(fill="x")
    ttk.Label(top, text=f"既往出院摘要覆核　　審閱者　{reviewer}").pack(side="left")
    ttk.Label(top, textvariable=counter).pack(side="right")
    ttk.Label(root, text="請先閱讀摘要。課本說明、家族史或單獨的 RA 縮寫不足以支持本人病史。"
              "「未見記載」需檢閱全部可用摘要。", padding=(12, 0, 12, 6)).pack(anchor="w")
    pane = ttk.Panedwindow(root, orient="horizontal")
    pane.pack(fill="both", expand=True, padx=10, pady=3)
    left, right = ttk.Frame(pane), ttk.Frame(pane)
    pane.add(left, weight=1)
    pane.add(right, weight=5)
    filt = ttk.Combobox(left, textvariable=pick, state="readonly", values=("全部","待覆核","已覆核"), width=14)
    filt.pack(fill="x")
    left_list = ttk.Frame(left)
    left_list.pack(fill="both", expand=True)
    items = tk.Listbox(left_list, exportselection=False, width=17)
    ls = ttk.Scrollbar(left_list, orient="vertical", command=items.yview)
    items.configure(yscrollcommand=ls.set)
    ls.pack(side="right", fill="y")
    items.pack(side="left", fill="both", expand=True)
    ttk.Label(right, textvariable=heading, padding=(0,3)).pack(anchor="w")
    nav = ttk.Frame(right)
    nav.pack(fill="x")
    ttk.Label(nav,text="閱讀摘要").pack(side="left")
    notes = ttk.Combobox(nav,textvariable=note_pick,state="readonly",width=11)
    notes.pack(side="left",padx=4)
    ttk.Label(nav,text="在本篇尋找").pack(side="left",padx=(10,2))
    search = ttk.Entry(nav,textvariable=query,width=18)
    search.pack(side="left")
    doc_frame = ttk.Frame(right)
    doc_frame.pack(fill="both", expand=True, pady=4)
    body = tk.Text(doc_frame,wrap="word",height=15,font=("TkFixedFont",10),state="disabled")
    scroll = ttk.Scrollbar(doc_frame,orient="vertical",command=body.yview)
    body.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right",fill="y")
    body.pack(fill="both",expand=True)
    body.tag_configure("find", background="#ffe393")

    def search_next(*_):
        body.tag_remove("find","1.0","end")
        if not query.get():
            return
        at = body.search(query.get(),"insert + 1c",stopindex="end",nocase=True)
        if not at:
            at = body.search(query.get(),"1.0",stopindex="end",nocase=True)
        if at:
            body.tag_add("find",at,f"{at}+{len(query.get())}c")
            body.mark_set("insert",at)
            body.see(at)
        else:
            messagebox.showinfo("摘要搜尋","本篇未找到該字詞。",parent=root)

    ttk.Button(nav,text="下一處",command=search_next).pack(side="left",padx=3)
    search.bind("<Return>",search_next)
    controls = ttk.LabelFrame(right,text="人工判定",padding=6)
    controls.pack(fill="x")
    ttk.Label(controls,text="判定").grid(row=0,column=0,sticky="w")
    ttk.Combobox(controls,textvariable=choice,state="readonly",values=list(DECISIONS.values()),width=26).grid(row=0,column=1,sticky="w")
    ttk.Label(controls,text="證據所在摘要").grid(row=0,column=2,sticky="e",padx=(8,2))
    anchors = ttk.Combobox(controls,textvariable=evidence,state="readonly",width=10)
    anchors.grid(row=0,column=3,sticky="w")
    ttk.Label(controls,text="判定依據（簡短轉述）").grid(row=1,column=0,columnspan=3,sticky="w")
    reason = tk.Text(controls,height=2,wrap="word")
    reason.grid(row=2,column=0,columnspan=4,sticky="ew")
    controls.columnconfigure(1,weight=1)
    ttk.Checkbutton(controls,text="我已親自檢閱作此判定所需的摘要與上下文",variable=attested).grid(row=3,column=0,columnspan=4,sticky="w")

    def note_text(*_):
        idx = notes.current()
        value = ""
        if idx >= 0 and idx < len(state["paths"]):
            value = state["paths"][idx].read_text(encoding="utf-8-sig")
        body.configure(state="normal")
        body.delete("1.0","end")
        body.insert("1.0",value)
        body.mark_set("insert","1.0")
        body.yview_moveto(0)
        body.configure(state="disabled")

    def form():
        return choice.get(), evidence.get(), reason.get("1.0","end-1c").strip(), attested.get()

    def load(k):
        state["key"]=k
        row=saved.get(k,{})
        state["revision"]=int(row.get("revision",0))
        paths=w.note_files.get(k,[])
        state["paths"]=paths
        vals=[f"摘要 {i+1}" for i in range(len(paths))]
        notes.configure(values=vals)
        note_pick.set(vals[0] if vals else "")
        note_text()
        anchors.configure(values=[""]+vals)
        ids=[p.stem for p in paths]
        anchor=row.get("evidence_note_id","")
        evidence.set(vals[ids.index(anchor)] if anchor in ids else "")
        heading.set((f"病例 {w.display[k]}　可閱摘要 {len(paths)}／{w.counts[k]} 篇"
                     + (f"　已保存第 {state['revision']} 版" if row else "　待覆核")) if k else "目前篩選無病例")
        choice.set(DECISIONS.get(row.get("decision"),""))
        reason.delete("1.0","end")
        reason.insert("1.0",row.get("reason",""))
        attested.set(bool(row.get("attested")))
        state["original"]=form()

    def discard():
        return not state["key"] or form()==state.get("original") or messagebox.askyesno(
            "未儲存變更","放棄此例尚未儲存的修改？",parent=root)

    def redraw(preferred=None):
        state["loading"]=True
        visible=[k for k in w.keys if pick.get()=="全部" or (k in saved)==(pick.get()=="已覆核")]
        state["visible"]=visible
        items.delete(0,"end")
        for k in visible:
            items.insert("end",f"{w.display[k]}　{'已覆核' if k in saved else '待覆核'}")
        counter.set(f"已覆核 {len(saved)}／{len(w.keys)}　待覆核 {len(w.keys)-len(saved)}")
        k=preferred if preferred in visible else (visible[0] if visible else None)
        if k:
            i=visible.index(k)
            items.selection_set(i)
            items.see(i)
        load(k)
        state["loading"]=False
        state["filter"]=pick.get()

    def select(*_):
        if state["loading"] or not items.curselection():
            return
        new=state["visible"][items.curselection()[0]]
        if new != state["key"]:
            if discard():
                load(new)
            else:
                items.selection_clear(0,"end")
                items.selection_set(state["visible"].index(state["key"]))

    def filter_changed(*_):
        if discard():
            redraw(state["key"])
        else:
            pick.set(state["filter"])

    def save():
        k=state["key"]
        if not k:
            return
        codes={v:d for d,v in DECISIONS.items()}
        anchor=anchors.current()
        note_id=state["paths"][anchor-1].stem if anchor>0 else ""
        try:
            w.save(con,k,reviewer,codes.get(choice.get(),""),note_id,form()[2],attested.get(),state["revision"])
        except (ValueError,sqlite3.Error) as exc:
            messagebox.showerror("尚未儲存",str(exc),parent=root)
            return
        old=state["visible"]
        i=old.index(k)
        saved.update(w.latest(con,reviewer))
        following=(old[i+1:]+old[:i])
        nxt=next((key for key in following if key not in saved),None)
        redraw(nxt or k)

    def export():
        if state["key"] and form()!=state.get("original"):
            messagebox.showinfo("匯出","請先儲存目前的修改，或切換病例放棄修改，再匯出。",parent=root)
            return
        path=filedialog.asksaveasfilename(parent=root,initialdir=w.folder,defaultextension=".csv",
                  initialfile="human_review_export.csv",filetypes=[("CSV","*.csv")])
        if path:
            try:
                w.export(con,reviewer,Path(path))
                messagebox.showinfo("匯出完成","已輸出本審閱者的逐例判定。此檔限授權研究環境使用。",parent=root)
            except OSError as exc:
                messagebox.showerror("匯出失敗",str(exc),parent=root)

    def close():
        if discard():
            root.destroy()

    ttk.Button(controls,text="儲存並前往下一件待覆核病例",command=save).grid(row=4,column=0,columnspan=4,sticky="e")
    ttk.Button(left,text="匯出本人的逐例紀錄",command=export).pack(fill="x")
    notes.bind("<<ComboboxSelected>>",note_text)
    items.bind("<<ListboxSelect>>",select)
    filt.bind("<<ComboboxSelected>>",filter_changed)
    root.protocol("WM_DELETE_WINDOW",close)
    redraw()
    root.mainloop()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--private-dir",type=Path,required=True)
    p.add_argument("--reviewer",default="")
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--check",action="store_true",help="validate local note inventory; show counts only")
    mode.add_argument("--export",type=Path,help="export the named reviewer's saved decisions to a restricted local CSV")
    a=p.parse_args()
    w=Worklist(a.private_dir)
    if a.check:
        complete=sum(w.counts[k]==len(w.note_files[k]) for k in w.keys)
        print(f"cases={len(w.keys)} notes_expected={sum(w.counts.values())} notes_available={sum(map(len,w.note_files.values()))} cases_with_matching_note_counts={complete}")
        if complete!=len(w.keys):
            sys.exit(2)
        return
    con=w.open_db()
    try:
        if a.export:
            w.export(con,a.reviewer.strip(),a.export)
        else:
            launch(w,con,a.reviewer)
    finally:
        con.close()


if __name__=="__main__":
    main()
