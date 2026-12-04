import React, { useEffect, useState } from "react";
import { api } from "../api.js";

const 态徽类 = (态) => (态 === "废" ? "态徽 废" : 态 === "收" ? "态徽 收" : "态徽 开");

export default function 补传轨() {
  const [窗, set窗] = useState([]);
  const [废回, set废回] = useState([]);
  const [错, set错] = useState("");
  const [讯, set讯] = useState("");
  const [阈值, set阈值] = useState("30000");
  const [核, set核] = useState(null);
  const [核号, set核号] = useState("");
  const [忙, set忙] = useState("");

  const 刷 = async () => {
    const [w, r] = await Promise.all([
      api("/api/列表/补传轨"),
      api("/api/列表/作废回执"),
    ]);
    set窗(w);
    set废回(r);
  };

  useEffect(() => {
    刷().catch((e) => set错(e.message));
  }, []);

  // 新开窗入口（珀色主钮）：阈值写服务端窗轨到期戳，扫描时钟在后端。
  const 开新窗 = async () => {
    set错("");
    set讯("");
    set忙("开新窗");
    try {
      const 超时毫秒 = Math.max(1, Number(阈值) || 30000);
      const r = await api("/api/开补传窗", {
        method: "POST",
        body: JSON.stringify({ 超时毫秒 }),
      });
      set讯(`新窗已开：${r.窗号}｜超时 ${r.超时毫秒}ms｜到期戳 ${r.到期戳ms}（服务端时钟）`);
      await 刷();
    } catch (e) {
      set错(e.message);
    } finally {
      set忙("");
    }
  };

  // 续冲入口（行内独立钮，与开新窗拆开、分色）：必须带本窗窗号。
  const 续冲此窗 = async (r) => {
    set错("");
    set讯("");
    set忙(`续冲:${r.窗号}`);
    try {
      const res = await api("/api/续冲旧窗", {
        method: "POST",
        body: JSON.stringify({ 窗号: r.窗号 }),
      });
      set讯(`续冲绿：${res.窗号} 落云 ${res.落数} 帧，窗已收口`);
      await 刷();
    } catch (e) {
      // 旧窗超时作废时后端 400 并携废回号——这正是「旧窗续冲红」的可见落点。
      set错(`旧窗续冲红：${e.message}`);
      await 刷();
    } finally {
      set忙("");
    }
  };

  const 扫一轮 = async () => {
    set错("");
    set讯("");
    set忙("扫描");
    try {
      const r = await api("/api/超时扫描一轮", { method: "POST", body: "{}" });
      set讯(`服务端扫描一轮完成：作废 ${r.作废数} 窗`);
      await 刷();
    } catch (e) {
      set错(e.message);
    } finally {
      set忙("");
    }
  };

  // 作废列点验：废回号/窗号点击 → 缓核对四字段。
  const 核验 = async (窗号) => {
    set错("");
    set核号(窗号);
    try {
      const k = await api(`/api/核废回?窗号=${encodeURIComponent(窗号)}`);
      set核(k);
    } catch (e) {
      set错(e.message);
    }
  };

  return (
    <div className="卡">
      <h2>补传轨 · 超时作废</h2>

      <div className="入口组">
        <span className="入口标">新窗入口</span>
        <input
          className="阈值入"
          type="number"
          min="1"
          value={阈值}
          onChange={(e) => set阈值(e.target.value)}
          aria-label="超时毫秒"
          title="补传窗超时毫秒；料袋 replay_void_ok 头为 80"
        />
        <span className="阈值单位">ms</span>
        <button className="珀" onClick={开新窗} disabled={忙 === "开新窗"}>
          {忙 === "开新窗" ? "开窗中…" : "开新窗"}
        </button>
        <button className="次" onClick={扫一轮} disabled={忙 === "扫描"}>
          {忙 === "扫描" ? "扫描中…" : "立即扫描一轮"}
        </button>
        <button className="次" onClick={() => 刷().catch((e) => set错(e.message))}>
          刷新
        </button>
        <span className="入口注">短超时可填 80（料袋头断言值）；扫描时钟只用服务端毫秒，不看页面倒计时像素</span>
      </div>

      {错 && <div className="错">✕ {错}</div>}
      {讯 && <div className="讯">✓ {讯}</div>}

      {核 && (
        <div className={`核验卡 ${核.核对点 === "通过" ? "过" : "未"}`}>
          <div className="核验头">
            <b>废回点验 · {核.窗号}</b>
            <button className="核钮" onClick={() => set核(null)}>收起</button>
          </div>
          <div className="核验网格">
            <div><span>窗号</span><b className="窗号码">{核.窗号}</b></div>
            <div><span>窗态</span><b><span className={态徽类(核.窗态)}>{核.窗态}</span></b></div>
            <div><span>作废回执有无</span><b className={核.作废回执有无 ? "核对通过" : "核对未过"}>{String(核.作废回执有无)}</b></div>
            <div><span>废回号</span><b className="废回号码">{核.废回号 || "（空）"}</b></div>
            <div><span>作废时</span><b>{核.作废时 || "—"}</b></div>
            <div><span>超时毫秒</span><b>{核.超时毫秒}</b></div>
            <div><span>当家</span><b>{核.当家 || "—"}</b></div>
            <div><span>核对点</span><b className={核.核对点 === "通过" ? "核对通过" : "核对未过"}>{核.核对点}</b></div>
          </div>
          {核.问题 && 核.问题.length > 0 && (
            <div className="核验问题">问题：{核.问题.join("；")}</div>
          )}
        </div>
      )}

      <div className="图例">
        <span className={态徽类("开")}>开</span>
        <span className={态徽类("收")}>收</span>
        <span className={态徽类("废")}>废（红列窗态）</span>
        <span className="图例隔" />
        <span className="废回号图例">废回-xxxxxxxxxx</span>
        <span>琥珀色废回号在「作废列」，点击可点验；窗态列与作废列分色</span>
      </div>

      <h2>窗（废回号与窗号同屏；行内「续冲此窗」是旧窗续冲入口）</h2>
      <table>
        <thead>
          <tr>
            <th>窗号</th>
            <th>环号</th>
            <th>补传段</th>
            <th>窗态列</th>
            <th>超时(ms)</th>
            <th>作废列（废回号）</th>
            <th>操作 / 续冲入口</th>
          </tr>
        </thead>
        <tbody>
          {窗.map((r) => (
            <tr key={r.窗号} className={r.态 === "废" ? "行废" : ""}>
              <td><span className="窗号码">{r.窗号}</span></td>
              <td>{r.环号}</td>
              <td>{r.起序}–{r.止序}</td>
              <td><span className={态徽类(r.态)}>{r.态}</span></td>
              <td>{r.超时毫秒 ?? "—"}</td>
              <td>
                {r.作废回执号 ? (
                  <button
                    type="button"
                    className="废回号"
                    title="点击核验作废回执（窗号/作废时/回执号/核对点）"
                    onClick={() => 核验(r.窗号)}
                  >
                    {r.作废回执号}
                  </button>
                ) : r.态 === "废" ? (
                  <span className="无废回">作废回执空</span>
                ) : (
                  <span className="无废回">—</span>
                )}
              </td>
              <td className="操作格">
                <button
                  type="button"
                  className="续冲钮"
                  onClick={() => 续冲此窗(r)}
                  disabled={忙 === `续冲:${r.窗号}`}
                >
                  {忙 === `续冲:${r.窗号}` ? "续冲中…" : "续冲此窗"}
                </button>
                <button type="button" className="核钮" onClick={() => 核验(r.窗号)}>
                  核验
                </button>
              </td>
            </tr>
          ))}
          {窗.length === 0 && (
            <tr><td colSpan={7} className="空表">暂无补传窗：先灌帧、钉水位，再「开新窗」</td></tr>
          )}
        </tbody>
      </table>

      <h2>作废回执栏（前缀「废回」，一窗一号；邻窗不串）</h2>
      <table>
        <thead>
          <tr>
            <th>回执号</th>
            <th>窗号</th>
            <th>环号</th>
            <th>作废时</th>
            <th>超时(ms)</th>
            <th>当家</th>
            <th>料袋键</th>
            <th>有效</th>
          </tr>
        </thead>
        <tbody>
          {废回.map((r) => (
            <tr key={r.回执号} className={r.有效 === 0 ? "行残" : ""}>
              <td>
                <button type="button" className="废回号" onClick={() => 核验(r.窗号)}>
                  {r.回执号}
                </button>
              </td>
              <td><button type="button" className="窗号钮" onClick={() => 核验(r.窗号)}>{r.窗号}</button></td>
              <td>{r.环号}</td>
              <td>{r.作废时}</td>
              <td>{r.超时毫秒}</td>
              <td>{r.当家}</td>
              <td>{r.袋键 || "—"}</td>
              <td>{r.有效 === 1 ? <span className="核对通过">有效</span> : <span className="核对未过">残卷</span>}</td>
            </tr>
          ))}
          {废回.length === 0 && (
            <tr><td colSpan={8} className="空表">作废回执栏为空（开窗超时作废后由扫描器/续冲闸落「废回-…」）</td></tr>
          )}
        </tbody>
      </table>
      {核号 && !核 && null}
    </div>
  );
}
