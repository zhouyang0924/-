import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertTriangle,
  CheckCircle2,
  FileText,
  Loader2,
  Recycle,
  Sparkles,
  UploadCloud,
  X,
} from "lucide-react";
import {
  CreateTaskResult,
  createTaskFromFile,
  createTaskFromText,
  getHealth,
} from "../lib/api";
import { cls, errMsg } from "../lib/utils";

const ACCEPT = ".pdf,.docx,.png,.jpg,.jpeg,.webp,.bmp,.tiff,.txt,.md";

const SAMPLE_TEXT = `房屋租赁合同

出租人（甲方）：王五，身份证号：110101************
承租人（乙方）：张三，身份证号：110102************

第一条（物业情况）
甲方同意将位于北京市朝阳区 XX 街 1 号楼 3 单元 502 室（建筑面积 56 ㎡）的房屋出租给乙方。

第二条（租赁期限）
租赁期为 12 个月，自 2025 年 1 月 1 日起至 2025 年 12 月 31 日止。

第三条（租金及支付方式）
月租金 5000 元，乙方需在每月 1 号前支付当月租金。逾期超过 7 日未付的，按未付金额每日 0.5% 收取滞纳金。

第四条（押金）
乙方须在签订本合同之日支付押金 10000 元。合同到期后，如乙方无违约行为，甲方应于乙方迁出后 30 日内退还押金。

第五条（使用限制）
乙方不得将房屋转租、分租，不得用于注册商户，不得改建房屋结构。

第六条（提前退租）
乙方如需提前退租，须提前 30 日书面通知甲方，并支付 2 个月租金作为违约金；全部押金不予退还。

第七条（维修与费用承担）
房屋本体损坏由甲方承担；由乙方使用不当造成的损坏由乙方承担。物业费由乙方承担，水电气网费由乙方按实际使用量缴纳。

第八条（争议解决）
如双方产生争议，由甲方所在地法院管辖。

甲方（签字）：_____________  日期：_____________
乙方（签字）：_____________  日期：_____________`;

export default function Upload() {
  const nav = useNavigate();
  const [dragOver, setDragOver] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [text, setText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [uploadPercent, setUploadPercent] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [health, setHealth] = useState<{ ok: boolean; msg: string } | null>(null);
  const [dedupHit, setDedupHit] = useState<{ id: string } | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    getHealth()
      .then((h) => {
        if (h.deepseek_configured) {
          setHealth({ ok: true, msg: `服务就绪 · 版本 ${h.version} · DeepSeek 已配置` });
        } else {
          setHealth({
            ok: false,
            msg: "后端未配置 DEEPSEEK_API_KEY，提交后会失败。请在 .env 中设置后重启服务。",
          });
        }
      })
      .catch(() =>
        setHealth({ ok: false, msg: "无法连接到后端，请检查 uvicorn 是否运行。" })
      );
  }, []);

  function pickFile(f: File | null | undefined) {
    if (!f) return;
    setFile(f);
    setText("");
    setError(null);
  }

  async function handleSubmit(force = false) {
    setError(null);
    setDedupHit(null);
    if (!file && !text.trim()) {
      setError("请上传文件或粘贴英文文本");
      return;
    }
    setSubmitting(true);
    setUploadPercent(file ? 0 : null);
    try {
      const resp: CreateTaskResult = file
        ? await createTaskFromFile(file, {
            force,
            onProgress: (loaded, total) => {
              setUploadPercent(Math.min(100, Math.round((loaded / total) * 100)));
            },
          })
        : await createTaskFromText(text.trim(), { force });
      if (resp.deduped && !force) {
        setDedupHit({ id: resp.id });
        return;
      }
      nav(`/tasks/${resp.id}`);
    } catch (e) {
      setError(errMsg(e) || "提交失败");
    } finally {
      setSubmitting(false);
      setUploadPercent(null);
    }
  }

  return (
    <div className="max-w-3xl mx-auto px-6 py-10">
      {/* Hero */}
      <div className="text-center mb-8">
        <div className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-brand-50 text-brand-700 text-[12px] font-medium mb-4">
          <Sparkles size={12} /> AI 合同审查工作台
        </div>
        <h1 className="text-3xl md:text-4xl font-bold text-slate-900 leading-tight">
          签合同前，先让 AI 为你看一道关
        </h1>
        <p className="text-[14px] text-slate-600 mt-3 max-w-2xl mx-auto leading-7">
          上传租房、劳动、借贷、服务、NDA 等合同 · PDF / Word / 图片。DeepSeek 会为你：
          <span className="text-brand-700">定位高风险条款、识别缺失条款、给出可改的修订建议。</span>
        </p>
      </div>

      {health && (
        <div
          className={cls(
            "flex items-start gap-2 px-3 py-2 text-[12.5px] rounded-md border mb-6",
            health.ok
              ? "bg-emerald-50 border-emerald-200 text-emerald-700"
              : "bg-rose-50 border-rose-200 text-rose-700"
          )}
        >
          {health.ok ? (
            <CheckCircle2 size={14} className="mt-0.5 shrink-0" />
          ) : (
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          )}
          <span>{health.msg}</span>
        </div>
      )}

      {/* Upload card */}
      <div className="bg-white rounded-xl border border-slate-200 shadow-card p-6">
        <div className="text-[13px] font-semibold text-slate-900 mb-3">上传合同文件</div>

        {/* Dropzone */}
        <div
          className={cls(
            "rounded-lg border-2 border-dashed py-10 text-center transition-all cursor-pointer",
            dragOver
              ? "border-brand-500 bg-brand-50/60"
              : "border-slate-300 bg-slate-50/50 hover:border-brand-400 hover:bg-brand-50/30"
          )}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragOver(false);
            pickFile(e.dataTransfer.files?.[0]);
          }}
          onClick={() => fileInputRef.current?.click()}
          role="button"
          tabIndex={0}
        >
          <input
            ref={fileInputRef}
            type="file"
            accept={ACCEPT}
            className="hidden"
            onChange={(e) => pickFile(e.target.files?.[0])}
          />
          <UploadCloud className="mx-auto text-brand-500 mb-2" size={32} strokeWidth={1.5} />
          <div className="text-[14px] text-slate-700 font-medium">
            点击或拖拽合同文件到此处
          </div>
          <div className="mt-1.5 text-[12px] text-slate-500">
            PDF · Word · 图片(自动 OCR) · Markdown · TXT · ≤ 20 MB
          </div>
          {file && (
            <div
              className="mt-4 inline-flex items-center gap-2 px-3 py-1.5 bg-white border border-slate-200 rounded-md text-[13px] text-slate-700 shadow-sm"
              onClick={(e) => e.stopPropagation()}
            >
              <FileText size={13} className="text-brand-600" />
              <span className="font-medium">{file.name}</span>
              <span className="text-slate-400 font-mono text-[11px]">
                {(file.size / 1024).toFixed(1)} KB
              </span>
              <button
                className="ml-2 text-slate-400 hover:text-rose-600 inline-flex items-center"
                onClick={(e) => {
                  e.stopPropagation();
                  setFile(null);
                  if (fileInputRef.current) fileInputRef.current.value = "";
                }}
              >
                <X size={13} />
              </button>
            </div>
          )}
        </div>

        {/* Or paste */}
        <div className="mt-6">
          <div className="flex items-center justify-between mb-2">
            <div className="text-[13px] font-semibold text-slate-900">
              或者粘贴合同全文
            </div>
            <button
              type="button"
              onClick={() => {
                setText(SAMPLE_TEXT);
                setFile(null);
                if (fileInputRef.current) fileInputRef.current.value = "";
              }}
              className="text-[12px] text-brand-600 hover:text-brand-700 hover:underline"
            >
              填入示例合同
            </button>
          </div>
          <textarea
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              if (e.target.value) setFile(null);
            }}
            placeholder="将合同全文粘贴到这里…"
            rows={8}
            className="w-full border border-slate-300 bg-white px-3 py-2.5 text-[13px] rounded-md focus:outline-none focus:ring-2 focus:ring-brand-500 focus:border-brand-500 font-mono leading-7 placeholder:text-slate-400 disabled:bg-slate-50"
            disabled={!!file}
          />
          {text && (
            <div className="text-[11px] text-slate-400 mt-1 text-right font-mono">
              {text.length} 字符
            </div>
          )}
        </div>

        {error && (
          <div className="mt-4 flex items-start gap-2 px-3 py-2 bg-rose-50 border border-rose-200 rounded-md text-[13px] text-rose-700">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {dedupHit && (
          <div className="mt-4 px-4 py-3 bg-emerald-50 border border-emerald-200 rounded-md text-[13px] flex items-start gap-3">
            <Recycle size={16} className="text-emerald-600 shrink-0 mt-0.5" />
            <div className="flex-1 leading-7">
              <div className="text-slate-900 font-semibold">这篇内容已经分析过了。</div>
              <div className="text-slate-700">
                系统检测到一份相同内容的已完成任务，可以直接打开复用结果（省 API 费用），也可以强制重新跑一遍。
              </div>
              <div className="mt-2 flex items-center gap-2">
                <button
                  onClick={() => nav(`/tasks/${dedupHit.id}`)}
                  className="inline-flex items-center gap-1 px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white text-[12px] font-medium rounded transition-colors"
                >
                  打开旧的分析 →
                </button>
                <button
                  onClick={() => handleSubmit(true)}
                  disabled={submitting}
                  className="inline-flex items-center gap-1 px-3 py-1.5 border border-slate-300 hover:border-brand-400 hover:text-brand-700 text-[12px] text-slate-700 rounded transition-colors"
                >
                  {submitting && <Loader2 size={11} className="animate-spin" />}
                  强制重读
                </button>
                <button
                  onClick={() => setDedupHit(null)}
                  className="text-[12px] text-slate-500 hover:text-slate-700 px-2 transition-colors"
                >
                  取消
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Submit row */}
        <div className="mt-6 flex justify-between items-center gap-4 flex-wrap">
          <div className="text-[11.5px] text-slate-500 max-w-md">
            一篇 4000 词的论文调用 DeepSeek 大约 ¥0.02–0.05，由 .env 中的 API Key 计费。
            相同内容会自动复用历史结果。
          </div>
          <button
            onClick={() => handleSubmit()}
            disabled={submitting || (!file && !text.trim())}
            className="inline-flex items-center gap-2 px-5 py-2.5 bg-brand-600 hover:bg-brand-700 text-white text-[14px] font-medium rounded-md shadow-sm disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            {submitting && <Loader2 size={14} className="animate-spin" />}
            {submitting ? "提交中…" : "开始深读 →"}
          </button>
        </div>

        {submitting && uploadPercent !== null && (
          <div className="mt-4">
            <div className="flex items-center justify-between text-[11.5px] text-slate-500 mb-1">
              <span>上传中…</span>
              <span className="font-mono">{uploadPercent}%</span>
            </div>
            <div className="h-1.5 rounded-full bg-slate-100 overflow-hidden">
              <div
                className="h-full bg-brand-500 transition-[width] duration-200"
                style={{ width: `${uploadPercent}%` }}
              />
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
