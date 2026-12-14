import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api, download, errorText } from "./api";
import type { Analysis, Survey, Topic } from "./api";
import { Back, Empty, formatDate, Icon, Notice, Status } from "./ui";

const sentiments = [
  ["positive", "Положительная", "#198362"],
  ["neutral", "Нейтральная", "#66758c"],
  ["negative", "Отрицательная", "#bd4961"],
  ["mixed", "Смешанная", "#9d620a"],
] as const;
const percent = new Intl.NumberFormat("ru-RU", { style: "percent", maximumFractionDigits: 1 });
const number = new Intl.NumberFormat("ru-RU");

function TopicCard({ topic }: { topic: Topic }) {
  const values = sentiments.map(([key, title, color]) => ({ title, color, value: topic.sentiment[key] }));
  const total = values.reduce((sum, item) => sum + item.value, 0);
  const groups = [
    { title: "Сильные стороны", items: topic.strengths },
    { title: "Проблемы", items: topic.problems },
    { title: "Предложения", items: topic.suggestions },
  ];
  return <article className="panel form-section topic-card">
    <div className="section-head"><div><h3>{topic.name}</h3><p className="muted">Упомянули {number.format(topic.respondent_count)} из опрошенных</p></div><strong className="topic-share">{percent.format(topic.share)}</strong></div>
    {!!total && <section className="sentiment">
      <h4>Тональность</h4>
      <div className="sentiment-bar" aria-hidden="true">{values.filter(({ value }) => value > 0).map(({ title, color, value }) =>
        <span key={title} style={{ backgroundColor: color, flexGrow: value, flexBasis: 0 }} />)}</div>
      <ul className="sentiment-legend">{values.map(({ title, color, value }) => <li key={title}><span style={{ backgroundColor: color }} aria-hidden="true" />{title} <strong>{value}</strong></li>)}</ul>
    </section>}
    <div className="topic-details">{groups.filter(({ items }) => items.length).map(({ title, items }) => <section key={title}><h4>{title}</h4><ul>{items.map((item, index) => <li key={index}>{item}</li>)}</ul></section>)}</div>
    {topic.quotes.length > 0 && <section className="quotes"><h4>Проверенные цитаты</h4>{topic.quotes.slice(0, 3).map((quote, index) => <blockquote key={index}>{quote}</blockquote>)}</section>}
  </article>;
}

export default function Results({ surveyId, demo }: { surveyId: number; demo: boolean }) {
  const base = "/surveys/" + surveyId;
  const [survey, setSurvey] = useState<Survey>();
  const [report, setReport] = useState<Analysis>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState<"analysis" | "archive" | "pdf" | "xlsx">();
  const [attempt, setAttempt] = useState(0);
  const [hidePoll, setHidePoll] = useState(false);

  useEffect(() => {
    let live = true;
    async function load() {
      try {
        const data = await api<Survey>(base);
        if (!live) return;
        setSurvey(data);
        if (!demo && (data.state === "draft" || data.state === "published")) return;
        const summary = await api<Analysis>(base + "/analysis");
        if (live) setReport(summary);
      } catch (reason) {
        if (live) setError(errorText(reason));
      }
    }
    void load();
    return () => { live = false; };
  }, [base, demo, attempt]);

  useEffect(() => {
    if (report?.state !== "analyzing" || hidePoll) return;
    let live = true;
    const timer = window.setTimeout(async () => {
      try {
        const summary = await api<Analysis>(base + "/analysis");
        if (live) setReport(summary);
      } catch (reason) {
        if (live) {
          setHidePoll(true);
          setError(errorText(reason));
        }
      }
    }, 1700);
    return () => { live = false; window.clearTimeout(timer); };
  }, [base, report, hidePoll]);

  async function act(action: NonNullable<typeof busy>) {
    setBusy(action);
    setError("");
    setNotice("");
    try {
      if (action === "analysis") {
        setHidePoll(false);
        setReport(await api<Analysis>(base + "/analysis", "POST"));
      } else if (action === "archive") {
        setSurvey(await api<Survey>(base + "/archive", "POST"));
        setReport((current) => current && { ...current, state: "archived" });
        setNotice("Опрос перенесён в архив.");
      } else {
        await download(base + "/export?format=" + action, "survey-" + surveyId + "." + action);
      }
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(undefined);
    }
  }

  function reload() {
    setError("");
    setHidePoll(false);
    setAttempt(attempt + 1);
  }

  const isReady = report?.state === "ready" || report?.state === "archived";
  const isPreview = demo && survey?.state === "published";
  const canExport = isReady && !isPreview;
  const canStart = report && !isReady && report.state !== "analyzing" && report.completed_interviews >= report.threshold;
  const locked = !demo && (survey?.state === "draft" || survey?.state === "published");

  return <>
    <Back href={base}>К опросу</Back>
    <header className="page-head detail-head"><div>{survey && <Status state={isPreview ? survey.state : report?.state ?? survey.state} />}<h1>Результаты опроса</h1>{survey && <p>{survey.title}</p>}</div>
      {canExport && <div className="actions" aria-label="Скачать отчёт">
        <button className="button" disabled={!!busy} onClick={() => void act("pdf")}><Icon name="download" size={17} />{busy === "pdf" ? "Скачиваем…" : "PDF"}</button>
        <button className="button" disabled={!!busy} onClick={() => void act("xlsx")}><Icon name="download" size={17} />{busy === "xlsx" ? "Скачиваем…" : "XLSX"}</button>
      </div>}
    </header>
    {error && <Notice error>{error} <button className="text-button" onClick={reload}>Обновить</button></Notice>}
    {notice && <Notice>{notice}</Notice>}
    {locked && <section className="panel"><Empty icon="clock" title="Опрос ещё открыт"><p>Анализ доступен после закрытия сбора ответов.</p><a className="button" href={base}>Перейти к опросу</a></Empty></section>}
    {!report && !locked && !error && <p role="status">Загружаем результаты…</p>}
    {report && <>
      <section className="panel result-metrics" aria-label="Охват опроса">
        <div><small>Завершённые интервью</small><strong>{number.format(report.completed_interviews)}</strong></div>
        {!!survey?.invited && <div><small>Приглашено</small><strong>{number.format(survey.invited)}</strong></div>}
        {!!survey?.invited && <div><small>Завершили</small><strong>{percent.format(report.completed_interviews / survey.invited)}</strong></div>}
        <div><small>Порог для анализа</small><strong>{number.format(report.threshold)}</strong></div>
        {isReady && <div><small>Темы в отчёте</small><strong>{number.format(report.topics.length)}</strong></div>}
      </section>
      {busy === "analysis" || report.state === "analyzing"
        ? <section className="panel" role="status"><Empty icon="chart" title="Анализируем ответы"><p>Отчёт появится здесь, когда анализ завершится.</p></Empty></section>
        : !isReady && <section className="panel"><Empty icon="chart" title={report.state === "error" ? "Анализ завершился с ошибкой" : canStart ? "Можно запустить анализ" : "Пока недостаточно интервью"}>
          {canStart ? <button className="button button-primary" disabled={!!busy} onClick={() => void act("analysis")}><Icon name="chart" size={17} />{report.state === "error" ? "Повторить анализ" : "Проанализировать"}</button>
            : <p>Для отчёта нужно не менее {report.threshold} завершённых интервью.</p>}
        </Empty></section>}
      {isReady && <>
        {isPreview && <Notice>Это предварительный просмотр. Чтобы получить PDF и XLSX, закройте сбор и запустите анализ ещё раз.</Notice>}
        <p className="analysis-meta"><span>{report.analyzed_at ? "Дата анализа — " + formatDate(report.analyzed_at) : "Дата анализа не указана"}</span><span>Кодбук, версия {report.codebook_version}</span><span>{report.llm_used ? "С использованием языковой модели" : "Без языковой модели"}</span></p>
        {report.topics.length ? <>
          <section className="panel form-section coverage-chart">
            <h2>Доля респондентов по темам</h2>
            <p className="muted">Один человек мог упомянуть несколько тем.</p>
            <div className="chart-frame" style={{ height: Math.max(220, report.topics.length * 38 + 48) }} aria-hidden="true">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={report.topics.slice(0, 30)} layout="vertical" margin={{ left: 0, right: 15, top: 4, bottom: 4 }}>
                  <CartesianGrid stroke="#e1e3ef" horizontal={false} />
                  <XAxis type="number" domain={[0, 1]} ticks={[0, 0.25, 0.5, 0.75, 1]} tickFormatter={(value: number) => percent.format(value)} fontSize={12} />
                  <YAxis width={110} type="category" dataKey="name" tickFormatter={(value: string) => value.length > 16 ? value.slice(0, 15) + "…" : value} fontSize={11} />
                  <Tooltip formatter={(value) => [percent.format(Number(value)), "Доля"]} cursor={{ fill: "#f2f1fc" }} />
                  <Bar dataKey="share" name="Доля" fill="#5843cc" radius={[0, 4, 4, 0]} maxBarSize={20} isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </section>
          <div className="stack"><h2>Темы и выводы</h2>{report.topics.map((topic, index) => <TopicCard topic={topic} key={topic.name + index} />)}</div>
        </> : <section className="panel"><Empty title="Нет тем для отчёта"><p>Ни одна тема не набрала нужного числа упоминаний.</p></Empty></section>}
        {canExport && report.state === "ready" && <button className="button" disabled={!!busy} onClick={() => void act("archive")}>{busy === "archive" ? "Архивируем…" : "Перенести в архив"}</button>}
      </>}
    </>}
  </>;
}
