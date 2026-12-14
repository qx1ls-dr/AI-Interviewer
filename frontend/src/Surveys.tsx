import { useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";
import { QRCodeSVG } from "qrcode.react";
import { api, errorText } from "./api";
import type { Invitation, Survey, SurveyForm, SurveyState } from "./api";
import { Back, copyText, Dialog, Empty, formatDate, Icon, Notice, stateLabels, Status } from "./ui";

const defaultTopics = [
  "Качество преподавания", "Доступность объяснений", "Практические занятия", "Учебные материалы",
  "Нагрузка", "Расписание", "Обратная связь", "Организация обучения", "Прочее",
];

const initialForm: SurveyForm = {
  title: "", goal: "", course: "", questions: ["", "", ""], threshold: 5,
  max_clarifications: 1, codebook: defaultTopics, deadline: null,
};

function surveyForm(survey: Survey): SurveyForm {
  const { title, goal, course, questions, threshold, max_clarifications, deadline, codebook } = survey;
  return { title, goal, course, questions, threshold, max_clarifications, deadline, codebook };
}

function localDate(value: string | null) {
  if (!value) return "";
  const date = new Date(value);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

export function SurveyList() {
  const [surveys, setSurveys] = useState<Survey[]>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("");
  useEffect(() => {
    let live = true;
    api<Survey[]>("/surveys").then((items) => { if (live) setSurveys(items); })
      .catch((reason) => { if (live) setError(errorText(reason)); });
    return () => { live = false; };
  }, [attempt]);

  const needle = query.trim().toLocaleLowerCase("ru");
  const visible = surveys?.filter((survey) => (!filter || filter === survey.state)
    && [survey.title, survey.course, survey.goal].some((value) => value.toLocaleLowerCase("ru").includes(needle)));

  return <>
    <header className="page-head list-head">
      <div><h1>Опросы</h1><p>Создавайте интервью, собирайте ответы и изучайте результаты.</p></div>
      <a className="button button-primary" href="/surveys/new"><Icon name="plus" size={19} />Создать опрос</a>
    </header>
    <section className="panel survey-register" aria-label="Список опросов">
      <div className="register-toolbar">
        <label className="search-field"><Icon name="search" size={18} /><input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Поиск по названию или курсу" aria-label="Поиск опросов" /></label>
        <select aria-label="Статус опросов" value={filter} onChange={(event) => setFilter(event.target.value)}>
          <option value="">Все статусы</option>
          {Object.entries(stateLabels).map(([state, label]) => <option value={state} key={state}>{label}</option>)}
        </select>
      </div>
      {error ? <div className="register-state stack"><Notice error>{error}</Notice><button className="button" onClick={() => { setError(""); setAttempt(attempt + 1); }}>Повторить</button></div>
        : !surveys ? <p className="register-state" role="status">Загружаем опросы…</p>
        : !visible?.length ? <Empty icon={surveys.length ? "search" : "doc"} title={surveys.length ? "Опросы не найдены" : "Пока нет опросов"}>
          {surveys.length
            ? <button className="button button-quiet" onClick={() => { setQuery(""); setFilter(""); }}>Сбросить фильтры</button>
            : <p>Создайте первый опрос и подготовьте вопросы для интервью.</p>}
        </Empty>
        : <>
          <div className="register-columns" aria-hidden="true"><span>Название</span><span>Статус</span><span>Интервью</span><span>Срок</span><span /></div>
          <ul className="survey-rows">
            {visible.map((survey) => <li key={survey.id}><a className="survey-row" href={"/surveys/" + survey.id}>
              <span className="survey-row-title"><span className="row-icon"><Icon name="doc" size={20} /></span><span><strong>{survey.title}</strong>{survey.course && <small>{survey.course}</small>}</span></span>
              <Status state={survey.state} />
              <span className="survey-count" title="Завершённые интервью"><Icon name="users" size={15} /><strong>{survey.completed ?? 0}</strong></span>
              <span className="survey-date">{survey.deadline ? formatDate(survey.deadline) : "Без срока"}</span>
              <Icon name="next" size={18} />
            </a></li>)}
          </ul>
        </>}
    </section>
  </>;
}

export function SurveyEditor({ surveyId, demo }: { surveyId?: number; demo: boolean }) {
  const [form, setForm] = useState(initialForm);
  const [topics, setTopics] = useState(defaultTopics.join("\n"));
  const [deadline, setDeadline] = useState("");
  const [keys, setKeys] = useState([0, 1, 2]);
  const nextKey = useRef(3);
  const [state, setState] = useState<SurveyState>();
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [generationError, setGenerationError] = useState("");
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState<"generate" | "save">();
  const topicsHint = useId();

  useEffect(() => {
    if (!surveyId) return;
    let live = true;
    api<Survey>("/surveys/" + surveyId).then((survey) => {
      if (!live) return;
      setForm(surveyForm(survey));
      setTopics(survey.codebook.join("\n"));
      setDeadline(localDate(survey.deadline));
      setKeys(survey.questions.map((_, index) => index));
      nextKey.current = survey.questions.length;
      setState(survey.state);
    }).catch((reason) => { if (live) setLoadError(errorText(reason)); });
    return () => { live = false; };
  }, [surveyId]);

  function update<K extends keyof SurveyForm>(field: K, value: SurveyForm[K]) {
    setForm((current) => ({ ...current, [field]: value }));
  }
  async function generate() {
    setReplace(false);
    setError("");
    setNotice("");
    setGenerationError("");
    if (!form.goal.trim()) { setGenerationError("Укажите цель опроса, чтобы подготовить вопросы."); return; }
    setBusy("generate");
    try {
      const proposed = await api<{ questions: string[] }>(surveyId ? "/surveys/" + surveyId + "/generate-plan" : "/surveys/generate-plan", "POST", {
        goal: form.goal.trim(),
        course: form.course.trim(),
      });
      setKeys(proposed.questions.map(() => nextKey.current++));
      update("questions", proposed.questions);
      setNotice("Вопросы добавлены. Проверьте и при необходимости отредактируйте их перед сохранением.");
    } catch (reason) {
      setGenerationError(errorText(reason));
    } finally {
      setBusy(undefined);
    }
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    setError("");
    setNotice("");
    setGenerationError("");
    const questions = form.questions.map((question) => question.trim());
    const codebook = [...new Set(topics.split("\n").map((topic) => topic.trim()).filter(Boolean))];
    if (!form.title.trim() || !form.goal.trim() || questions.some((question) => !question)) {
      setError("Заполните название, цель и все вопросы.");
      return;
    }
    if (!codebook.length || codebook.length > 30 || codebook.some((topic) => topic.length > 100)) {
      setError("В кодбуке должно быть от 1 до 30 тем, до 100 символов каждая.");
      return;
    }
    setBusy("save");
    try {
      const saved = await api<Survey>(surveyId ? "/surveys/" + surveyId : "/surveys", surveyId ? "PATCH" : "POST", {
        ...form, title: form.title.trim(), goal: form.goal.trim(), course: form.course.trim(),
        questions, codebook, deadline: deadline ? new Date(deadline).toISOString() : null,
      });
      window.location.assign("/surveys/" + saved.id);
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(undefined);
    }
  }

  const backHref = surveyId ? "/surveys/" + surveyId : "/";
  if (loadError) return <div className="stack"><Back href={backHref}>Назад</Back><Notice error>{loadError}</Notice><button className="button" onClick={() => window.location.reload()}>Повторить</button></div>;
  if (surveyId && !state) return <p role="status">Загружаем черновик…</p>;
  if (state && state !== "draft") return <div className="stack"><Back href={backHref}>К опросу</Back><Notice error>Редактировать можно только черновик.</Notice></div>;

  return <>
    <Back href={backHref}>{surveyId ? "К опросу" : "К опросам"}</Back>
    <header className="page-head"><div><h1>{surveyId ? "Редактировать черновик" : "Новый опрос"}</h1><p>Задайте цель и подготовьте сценарий интервью.</p></div></header>
    <form className="editor stack" onSubmit={save}>
      <section className="panel form-section" aria-labelledby="basics">
        <h2 id="basics">Об опросе</h2>
        <label>Название<input name="title" value={form.title} onChange={(event) => update("title", event.target.value)} maxLength={200} required placeholder="Например, обратная связь по практическим занятиям" /></label>
        <label>Курс<input name="course" value={form.course} onChange={(event) => update("course", event.target.value)} maxLength={200} placeholder="Название дисциплины" /></label>
        <label>Цель опроса<textarea name="goal" value={form.goal} onChange={(event) => update("goal", event.target.value)} maxLength={2000} required rows={3} placeholder="Что вы хотите узнать от участников?" /></label>
      </section>
      <section className="panel form-section" aria-labelledby="questions">
        <div className="section-head"><div><h2 id="questions">Основные вопросы</h2><p className="muted">Добавьте от 3 до 5 вопросов. Интервьюер задаст их по порядку.</p></div>
          <button className="button button-soft" type="button" disabled={!!busy} onClick={() => form.questions.some((value) => value.trim()) ? setReplace(true) : void generate()}><Icon name="spark" size={17} />{busy === "generate" ? "Готовим вопросы…" : "Сгенерировать вопросы"}</button>
        </div>
        {generationError && <Notice error>{generationError}</Notice>}
        {notice && <Notice>{notice}</Notice>}
        {form.questions.map((question, index) => <div className="question-input" key={keys[index]}>
          <label>Вопрос {index + 1}<input name={"question-" + (index + 1)} value={question} onChange={(event) => update("questions", form.questions.map((value, i) => i === index ? event.target.value : value))} required maxLength={500} /></label>
          {form.questions.length > 3 && <button className="button icon-button" type="button" aria-label={"Удалить вопрос " + (index + 1)} onClick={() => {
            update("questions", form.questions.filter((_, i) => i !== index));
            setKeys(keys.filter((_, i) => i !== index));
          }}><Icon name="trash" size={17} /></button>}
        </div>)}
        {form.questions.length < 5 && <button className="button editor-add" type="button" onClick={() => {
          update("questions", [...form.questions, ""]);
          setKeys([...keys, nextKey.current++]);
        }}><Icon name="plus" size={17} />Добавить вопрос</button>}
      </section>
      <section className="panel form-section" aria-labelledby="settings">
        <h2 id="settings">Настройки интервью и анализа</h2>
        <div className="fields-grid">
          <label>Уточнений на вопрос<select name="max_clarifications" value={form.max_clarifications} onChange={(event) => update("max_clarifications", Number(event.target.value))}><option value={0}>0 — без уточнений</option><option value={1}>1 уточнение</option><option value={2}>До 2 уточнений</option></select></label>
          <label>Порог видимости<input name="threshold" type="number" min={5} max={500} value={Number.isNaN(form.threshold) ? "" : form.threshold} onChange={(event) => update("threshold", event.target.valueAsNumber)} required /><small>Минимум завершённых интервью для анализа.</small></label>
          <label>Срок окончания<input name="deadline" type="datetime-local" value={deadline} onChange={(event) => setDeadline(event.target.value)} /><small>Ваше местное время. Поле можно оставить пустым.</small></label>
        </div>
        <label>Кодбук<textarea name="codebook" aria-describedby={topicsHint} value={topics} onChange={(event) => setTopics(event.target.value)} rows={6} required /><small id={topicsHint}>Темы для группировки ответов. Одна тема на строку.</small></label>
      </section>
      {error && <Notice error>{error}</Notice>}
      <div className="actions"><button className="button button-primary" type="submit" disabled={!!busy}>{busy === "save" ? "Сохраняем…" : demo ? "Сохранить опрос" : surveyId ? "Сохранить изменения" : "Сохранить черновик"}</button><a className="button" href={backHref}>Отмена</a></div>
    </form>
    {replace && <Dialog title="Заменить текущие вопросы?" onClose={() => setReplace(false)}><p>Новые вопросы заменят те, что уже введены в редакторе.</p><div className="actions"><button className="button" onClick={() => setReplace(false)}>Отмена</button><button className="button button-primary" onClick={generate}>Заменить вопросы</button></div></Dialog>}
  </>;
}

type Share = { url: string; label: string };
function SurveyInvitations({ survey, demo }: { survey: Survey; demo: boolean }) {
  const [batch, setBatch] = useState(1);
  const [invites, setInvites] = useState<Invitation[]>([]);
  const [share, setShare] = useState<Share>();
  const [revoking, setRevoking] = useState<Invitation>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const base = window.location.origin + "/s/" + survey.id;
  const invitationUrl = (token: string) => base + "#" + token;
  const expired = !!survey.deadline && new Date(survey.deadline).getTime() <= Date.now();

  async function issue(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      const issued = await api<Invitation[]>("/surveys/" + survey.id + "/invitations", "POST", { count: batch });
      setInvites((previous) => [...issued, ...previous]);
      setFeedback("Приглашения созданы: " + issued.length + ".");
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }
  async function copy(value: string, multiple = false) {
    setError("");
    setFeedback("");
    try {
      await copyText(value);
      setFeedback(multiple ? "Ссылки скопированы." : "Ссылка скопирована.");
    } catch (reason) {
      setError(errorText(reason));
    }
  }
  async function revoke(invite: Invitation) {
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      await api("/surveys/" + survey.id + "/invitations/" + invite.id, "DELETE");
      setInvites((previous) => previous.filter((item) => item.id !== invite.id));
      setFeedback("Приглашение отозвано.");
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setRevoking(undefined);
      setBusy(false);
    }
  }

  if (survey.state !== "published") return null;
  return <section className="panel form-section invitations" aria-labelledby="sharing">
    <h2 id="sharing">Приглашения</h2>
    {expired ? <Notice>Срок опроса истёк. Новые интервью недоступны.</Notice> : demo ? <>
      <p className="muted">В демо одна ссылка подходит всем участникам.</p>
      <div className="link-copy"><input readOnly value={base} aria-label="Ссылка на интервью" onFocus={(event) => event.target.select()} /></div>
      <div className="actions"><button className="button" onClick={() => void copy(base)}><Icon name="copy" size={17} />Копировать ссылку</button><button className="button" onClick={() => setShare({ url: base, label: "QR-код опроса" })}><Icon name="qr" size={17} />Показать QR</button><a className="button button-quiet" href={base} target="_blank" rel="noreferrer">Открыть интервью <Icon name="next" size={15} /></a></div>
    </> : <>
      <p className="muted">Каждому участнику нужна своя ссылка. Скопируйте ссылки перед уходом со страницы.</p>
      <form className="invite-form" onSubmit={issue}><label>Количество<input type="number" min={1} max={500} required value={Number.isNaN(batch) ? "" : batch} onChange={(event) => setBatch(event.target.valueAsNumber)} /></label><button className="button button-primary" disabled={busy}><Icon name="plus" size={17} />{busy ? "Подождите…" : "Создать приглашения"}</button></form>
      {invites.length > 0 && <>
        {invites.length > 1 && <button className="button" onClick={() => void copy(invites.map(({ token }) => invitationUrl(token)).join("\n"), true)}><Icon name="copy" size={17} />Скопировать все ссылки</button>}
        <ul className="invite-list">{invites.map((invite) => <li key={invite.id}>
          <div><label>Приглашение №{invite.id}<input aria-label={"Ссылка приглашения " + invite.id} readOnly value={invitationUrl(invite.token)} onFocus={(event) => event.target.select()} /></label></div>
          <div className="actions">
            <button type="button" className="button icon-button" aria-label={"Копировать ссылку " + invite.id} onClick={() => void copy(invitationUrl(invite.token))}><Icon name="copy" size={17} /></button>
            <button type="button" className="button icon-button" aria-label={"QR-код приглашения " + invite.id} onClick={() => setShare({ url: invitationUrl(invite.token), label: "QR-код приглашения №" + invite.id })}><Icon name="qr" size={17} /></button>
            <button type="button" className="button icon-button" disabled={busy} aria-label={"Отозвать приглашение " + invite.id} onClick={() => setRevoking(invite)}><Icon name="trash" size={17} /></button>
          </div>
        </li>)}</ul>
      </>}
    </>}
    {feedback && <Notice>{feedback}</Notice>}{error && <Notice error>{error}</Notice>}
    {share && <Dialog title={share.label} onClose={() => setShare(undefined)}>
      <div className="qr-box"><QRCodeSVG aria-label={share.label} title={share.label} value={share.url} size={210} marginSize={4} /></div>
      <button className="button" onClick={() => void copy(share.url)}><Icon name="copy" size={17} />Копировать ссылку</button>
      {feedback && <Notice>{feedback}</Notice>}{error && <Notice error>{error}</Notice>}
    </Dialog>}
    {revoking && <Dialog title="Отозвать приглашение?" onClose={() => !busy && setRevoking(undefined)}><p>Участник больше не сможет начать интервью по этой ссылке.</p><div className="actions"><button className="button" disabled={busy} onClick={() => setRevoking(undefined)}>Отмена</button><button className="button button-danger" disabled={busy} onClick={() => void revoke(revoking)}>Отозвать</button></div></Dialog>}
  </section>;
}

export function SurveyDetail({ surveyId, demo }: { surveyId: number; demo: boolean }) {
  const [survey, setSurvey] = useState<Survey>();
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [closing, setClosing] = useState(false);
  const [publishing, setPublishing] = useState(false);

  useEffect(() => {
    let live = true;
    api<Survey>("/surveys/" + surveyId).then((data) => { if (live) setSurvey(data); })
      .catch((reason) => { if (live) setError(errorText(reason)); });
    return () => { live = false; };
  }, [surveyId]);

  async function act(action: "publish" | "close" | "copy") {
    if (!survey) return;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      if (action === "copy") {
        const duplicate = await api<Survey>("/surveys", "POST", {
          ...surveyForm(survey), title: survey.title.slice(0, 192) + " — копия", deadline: null,
        });
        window.location.assign("/surveys/" + duplicate.id);
        return;
      }
      setSurvey(await api<Survey>("/surveys/" + surveyId + "/" + action, "POST"));
      setFeedback(action === "publish" ? "Опрос опубликован." : "Сбор ответов закрыт.");
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
      setClosing(false);
      setPublishing(false);
    }
  }

  if (!survey) return <div className="stack"><Back href="/">К опросам</Back>{error ? <><Notice error>{error}</Notice><button className="button" onClick={() => window.location.reload()}>Повторить</button></> : <p role="status">Загружаем опрос…</p>}</div>;

  return <>
    <Back href="/">К опросам</Back>
    <header className="page-head detail-head"><div><Status state={survey.state} /><h1>{survey.title}</h1>{survey.course && <p>{survey.course}</p>}</div>
      <div className="actions">{survey.state === "draft"
        ? <><a className="button" href={"/surveys/" + surveyId + "/edit"}>Редактировать</a><button className="button button-primary" disabled={busy} onClick={() => setPublishing(true)}>Опубликовать</button></>
        : <a className="button button-primary" href={"/results/" + surveyId}><Icon name="chart" size={18} />Результаты</a>}</div>
    </header>
    <div className="detail-grid">
      <div className="stack">
        <section className="panel form-section">
          <h2>План интервью</h2><p className="preserve">{survey.goal}</p>
          <ol className="plan-list">{survey.questions.map((question, index) => <li key={index}><span>{index + 1}</span>{question}</li>)}</ol>
        </section>
        <SurveyInvitations survey={survey} demo={demo} />
      </div>
      <aside className="stack">
        <section className="panel form-section">
          <h2>Настройки</h2>
          <dl className="fact-list">
            <div><dt>Срок окончания</dt><dd>{survey.deadline ? formatDate(survey.deadline) : "Без срока"}</dd></div>
            <div><dt>Порог для анализа</dt><dd>{survey.threshold} интервью</dd></div>
            <div><dt>Уточнений на вопрос</dt><dd>{survey.max_clarifications}</dd></div>
          </dl>
          <details className="codebook"><summary>Темы кодбука ({survey.codebook.length})</summary><ul>{survey.codebook.map((topic) => <li key={topic}>{topic}</li>)}</ul></details>
        </section>
        <section className="panel form-section detail-actions" aria-label="Действия с опросом">
          <button className="button" disabled={busy} onClick={() => void act("copy")}><Icon name="copy" size={17} />Создать копию</button>
          {survey.state === "published" && <button className="button button-danger" disabled={busy} onClick={() => setClosing(true)}>Закрыть сбор ответов</button>}
        </section>
      </aside>
    </div>
    {error && <Notice error>{error}</Notice>}{feedback && <Notice>{feedback}</Notice>}
    {publishing && <Dialog title="Опубликовать опрос?" onClose={() => !busy && setPublishing(false)}><p>Проверьте план и срок. После публикации можно создать приглашения, а план становится недоступен для редактирования.</p><div className="actions"><button className="button" disabled={busy} onClick={() => setPublishing(false)}>Отмена</button><button className="button button-primary" disabled={busy} onClick={() => void act("publish")}>{busy ? "Публикуем…" : "Опубликовать"}</button></div></Dialog>}
    {closing && <Dialog title="Закрыть сбор ответов?" onClose={() => !busy && setClosing(false)}><p>Участники больше не смогут начать или продолжить интервью.</p><div className="actions"><button className="button" disabled={busy} onClick={() => setClosing(false)}>Отмена</button><button className="button button-danger" disabled={busy} onClick={() => void act("close")}>{busy ? "Закрываем…" : "Закрыть сбор ответов"}</button></div></Dialog>}
  </>;
}
