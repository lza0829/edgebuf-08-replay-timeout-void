import React, { useEffect, useState } from "react";
import { api } from "../api.js";

const 态徽类 = (态) => (态 === "废" ? "态徽 废" : 态 === "收" ? "态徽 收" : "态徽 开");

export default function 缓核对() {
  const [k, setK] = useState(null);
  const [错, set错] = useState("");
  const 刷 = () => api("/api/缓核对").then(setK).catch((e) => set错(e.message));
  useEffect(() => { 刷(); }, []);
  const 半截 = async () => {
    set错("");
    try {
      await api("/api/半截清缓", { method: "POST", body: "{}" });
      刷();
    } catch (e) { set错(e.message); }
  };
  return (
    <div className="卡">
      <h2>缓核对</h2>
      <div className="行">
        <button className="珀" onClick={刷}>再核一次</button>
        <button className="次" onClick={半截}>半截清缓</button>
      </div>
      {错 && <div className="错">{错}</div>}
      {k && (
        <>
          <ul className="徽">
            <li><b className={k.核对位 === "通过" ? "核对通过" : "核对未过"}>{k.核对位}</b><span>核对位</span></li>
            <li><b>{String(k.环占用对齐)}</b><span>环占用对齐</span></li>
            <li><b>{String(k.水位未越尾)}</b><span>水位未越尾</span></li>
            <li><b>{String(k.半截脏)}</b><span>半截脏</span></li>
            <li><b>{k.云落行}</b><span>云落行</span></li>
          </ul>

          <h2>补传窗缓核对（窗号 · 作废回执有无 · 窗态 · 核对点）</h2>
          <table>
            <thead>
              <tr>
                <th>窗号</th>
                <th>窗态</th>
                <th>作废回执有无</th>
                <th>废回号</th>
                <th>核对点</th>
                <th>问题</th>
              </tr>
            </thead>
            <tbody>
              {(k.补传窗核对 || []).map((x) => (
                <tr key={x.窗号} className={x.核对点 === "通过" ? "" : "行残"}>
                  <td><span className="窗号码">{x.窗号}</span></td>
                  <td><span className={态徽类(x.窗态)}>{x.窗态}</span></td>
                  <td className={x.作废回执有无 ? "核对通过" : ""}>{String(x.作废回执有无)}</td>
                  <td><span className="废回号码">{x.废回号 || "—"}</span></td>
                  <td>
                    <b className={x.核对点 === "通过" ? "核对通过" : "核对未过"}>{x.核对点}</b>
                  </td>
                  <td>{(x.问题 || []).join("；") || "—"}</td>
                </tr>
              ))}
              {(k.补传窗核对 || []).length === 0 && (
                <tr><td colSpan={6} className="空表">暂无补传窗</td></tr>
              )}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
