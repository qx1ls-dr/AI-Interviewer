import { useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { api, ApiError, errorText } from "./api";
import type { Preview, Session, Survey, Turn } from "./api";
import { Brand, Dialog, Empty, Icon, Notice } from "./ui";

function randomBytes(length: number) {
  return crypto.getRandomValues(new Uint8Array(length));
}

function hex(bytes: Uint8Array) {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function uuid() {
  const b = randomBytes(16);
  b[6] = (b[6] & 15) | 64;
  b[8] = (b[8] & 63) | 128;
  return [b.slice(0, 4), b.slice(4, 6), b.slice(6, 8), b.slice(8, 10), b.slice(10)].map(hex).join("-");
}

function browserKey(storageId: string) {
  const existing = sessionStorage.getItem(storageId);
  if (existing) return existing;
  const key = hex(randomBytes(32));
  sessionStorage.setItem(storageId, key);
  return key;
}

function headingFor(session: Session | undefined) {
  if (session?.status === "review") return "Проверка резюме";
  if (session?.status === "confirmed") return "Интервью завершено";
  if (session?.status === "crisis") return "Интервью остановлено";
  if (session) return "Вопрос " + Math.min(session.question_index + 1, session.count) + " из " + session.count;
  return "";
}

export default function Interview({ surveyId, secure, token, demoModel }: { surveyId: number; secure: boolean; token: string; demoModel: boolean }) {
  const protectedInterview = secure || !!token;
  const keyPrefix = "interview:" + surveyId + ":" + token;
  const key = useRef("");
  const refreshCount = useRef(0);
  const inFlight = useRef(false);
  const [preview, setPreview] = useState<Preview>();
  const [session, setSession] = useState<Session>();
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState<"start" | "send" | "finish" | "confirm" | "delete" | "refresh">();
  const [draft, setDraft] = useState("");
  function storeDraft(value: string) {
    setDraft(value);
    try {
      if (value && session) {
        sessionStorage.setItem(keyPrefix + ":draft", JSON.stringify({ version: session.version, text: value }));
      } else {
        sessionStorage.removeItem(keyPrefix + ":draft");
      }
    } catch { /* Вкладка без хранилища сохраняет ввод в памяти. */ }
  }
  const [retry, setRetry] = useState<Turn>();
  const [recap, setRecap] = useState("");
  const [rating, setRating] = useState(0);
  const [crisisNote, setCrisisNote] = useState("");
  const [deleted, setDeleted] = useState(false);
  const [deleteConfirm, setDeleteConfirm] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const transcript = useRef<HTMLDivElement>(null);
  const composer = useRef<HTMLTextAreaElement>(null);
  const initialReview = useRef(false);

  useEffect(() => {
    let live = true;
    async function init() {
      try {
        if (protectedInterview && !/^[\w-]{32,128}$/.test(token)) {
          throw new Error("Для участия нужна действующая ссылка-приглашение. Попросите организатора прислать её снова.");
        }
        try {
          key.current = browserKey(keyPrefix + ":key");
        } catch {
          if (protectedInterview) throw new Error("Разрешите хранение данных сайта в браузере и откройте приглашение снова.");
          key.current = hex(randomBytes(32));
        }
        let info: Preview;
        if (protectedInterview) {
          info = await api<Preview>("/invitations/preview", "POST", { token }, key.current);
          if (info.id !== surveyId) throw new Error("Ссылка относится к другому опросу. Проверьте приглашение.");
        } else {
          const survey = await api<Survey>("/surveys/" + surveyId);
          let sessionId: number | null = null;
          try { sessionId = Number(sessionStorage.getItem(keyPrefix + ":session")) || null; } catch { /* Демо допускает работу без хранилища. */ }
          info = { id: survey.id, title: survey.title, goal: survey.goal, count: survey.questions.length, session_id: sessionId };
        }
        if (!live) return;
        if (info.session_id) {
          try {
            const restored = await api<Session>("/sessions/" + info.session_id, "GET", undefined, key.current);
            if (!live) return;
            setSession(restored);
            if (restored.status === "active" && !restored.pending) {
              try {
                const saved = JSON.parse(sessionStorage.getItem(keyPrefix + ":draft") || "null");
                if (saved?.version === restored.version && typeof saved.text === "string") setDraft(saved.text);
              } catch { /* Повреждённый локальный черновик не блокирует восстановление. */ }
            }
            setRecap(restored.summary ?? "");
            const last = restored.messages.at(-1);
            if (restored.pending && last?.role === "user") {
              setRetry({ client_message_id: restored.pending, version: restored.version, content: last.content });
            }
          } catch (reason) {
            if (protectedInterview || !(reason instanceof ApiError && reason.status === 404)) throw reason;
          }
        }
        if (live) setPreview(info);
      } catch (reason) {
        if (live) setLoadError(errorText(reason));
      }
    }
    void init();
    return () => { live = false; };
  }, [attempt, keyPrefix, protectedInterview, surveyId, token]);

  useEffect(() => {
    if (transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [session?.messages.length, busy]);

  async function perform(task: NonNullable<typeof busy>, run: () => Promise<void>) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(task);
    setError("");
    try {
      await run();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      inFlight.current = false;
      setBusy(undefined);
    }
  }

  async function refresh(id: number) {
    const number = ++refreshCount.current;
    const updated = await api<Session>("/sessions/" + id, "GET", undefined, key.current);
    if (number === refreshCount.current) {
      setSession(updated);
      setRecap(updated.summary ?? "");
    }
    return updated;
  }

  async function start() {
    if (!consent || !preview) return;
    await perform("start", async () => {
      const started = await api<{ session_id: number; message: string; version: number }>(
        "/surveys/" + surveyId + "/sessions", "POST", { token, consent: true }, key.current,
      );
      try { sessionStorage.setItem(keyPrefix + ":session", String(started.session_id)); } catch { /* Защищённое приглашение восстанавливается на сервере. */ }
      setSession({
        session_id: started.session_id, summary: null, version: started.version, pending: null,
        status: "active", messages: [{ role: "assistant", content: started.message }], question_index: 0,
        count: preview.count, can_delete: true, crisis_contacts: null,
      });
      await refresh(started.session_id);
      window.requestAnimationFrame(() => composer.current?.focus());
    });
  }

  async function send(turn: Turn) {
    if (!session) return;
    await perform("send", async () => {
      setRetry(turn);
      storeDraft("");
      const payload = session.pending === turn.client_message_id
        ? { client_message_id: turn.client_message_id, version: turn.version }
        : turn;
      await api("/sessions/" + session.session_id + "/messages", "POST", payload, key.current);
      await refresh(session.session_id);
      setRetry(undefined);
      window.requestAnimationFrame(() => composer.current?.focus());
    });
  }

  function submitAnswer(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || session.status !== "active" || retry || session.pending || !draft.trim()) return;
    void send({ client_message_id: uuid(), version: session.version, content: draft.trim() });
  }

  function onComposerKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  }

  async function reloadSession() {
    if (!session) return;
    await perform("refresh", async () => {
      const updated = await refresh(session.session_id);
      const last = updated.messages.at(-1);
      const sameTurn = retry && retry.version === updated.version ? retry : undefined;
      if (updated.pending && last?.role === "user") {
        setRetry(sameTurn?.client_message_id === updated.pending ? sameTurn
          : { client_message_id: updated.pending, version: updated.version, content: last.content });
      } else {
        setRetry(undefined);
        if (sameTurn && updated.status === "active") storeDraft(sameTurn.content);
      }
    });
  }

  async function finish() {
    if (!session) return;
    const id = session.session_id;
    await perform("finish", async () => {
      const result = await api<{ summary: string }>("/sessions/" + id + "/finish", "POST", undefined, key.current);
      setSession((current) => current && { ...current, status: "review", summary: result.summary });
      setRecap(result.summary);
      storeDraft("");
    });
  }

  useEffect(() => {
    if (session?.status === "review" && !session.summary && !initialReview.current) {
      initialReview.current = true;
      const id = session.session_id;
      inFlight.current = true;
      api<{ summary: string }>("/sessions/" + id + "/finish", "POST", undefined, key.current).then((result) => {
        setSession((current) => current?.session_id === id ? { ...current, summary: result.summary } : current);
        setRecap(result.summary);
      }).catch((reason) => setError(errorText(reason))).finally(() => {
        inFlight.current = false;
        setBusy(undefined);
      });
    }
  }, [session]);

  async function confirm(event: FormEvent) {
    event.preventDefault();
    if (!session || !recap.trim()) return;
    await perform("confirm", async () => {
      const result = await api<{ message: string; is_crisis?: boolean; crisis_contacts?: string }>(
        "/sessions/" + session.session_id + "/confirm", "POST", { summary: recap.trim(), rating: rating || undefined }, key.current,
      );
      if (result.is_crisis) setCrisisNote(result.message);
      setSession((current) => current && {
        ...current,
        status: result.is_crisis ? "crisis" : "confirmed",
        crisis_contacts: result.crisis_contacts ?? null,
      });
      await refresh(session.session_id);
    });
  }

  async function remove() {
    if (!session?.can_delete) return;
    await perform("delete", async () => {
      try {
        await api("/sessions/" + session.session_id, "DELETE", undefined, key.current);
        try {
          sessionStorage.removeItem(keyPrefix + ":session");
          sessionStorage.removeItem(keyPrefix + ":key");
        } catch { /* Сервер уже подтвердил удаление. */ }
        setSession(undefined);
        storeDraft("");
        setDeleted(true);
      } finally {
        setDeleteConfirm(false);
      }
    });
  }

  const showError = !!error;
  const pending = session?.pending || retry;
  const question = headingFor(session);
  const completedSteps = session && session.status === "active" ? session.question_index : preview?.count ?? 0;
  const skipFirst = session?.messages.some(({ role }) => role === "user");

  return <main className="public-shell interview-shell">
    <Brand />
    {loadError ? <section className="panel public-panel stack"><h1>Интервью недоступно</h1><Notice error>{loadError}</Notice><button className="button" onClick={() => { setLoadError(""); setAttempt(attempt + 1); }}>Повторить</button></section>
      : !preview ? <p role="status">Загружаем интервью…</p>
      : <>
        <header className="interview-head"><h1>{preview.title}</h1>{!session && !deleted && <p className="muted preserve">{preview.goal}</p>}</header>
        {deleted ? <section className="panel" role="status"><Empty icon="check" title="Ответы удалены"><p>Участие в опросе завершено.</p></Empty></section>
          : !session ? <section className="panel public-panel stack" aria-labelledby="consent-title">
            <div className="section-head"><div className="feature-icon"><Icon name="shield" size={25} /></div><span className="subtle-chip">{preview.count} {preview.count === 5 ? "вопросов" : "вопроса"} · 3–7 минут</span></div>
            <h2 id="consent-title">Перед началом интервью</h2>
            {demoModel && <Notice>Подключена демонстрационная модель. Используйте синтетические данные.</Notice>}
            <p>Участие добровольное. Платформа обрабатывает ваши ответы для подготовки сводки по опросу. ИИ может использовать обезличенный текст, чтобы задать уточняющие вопросы.</p>
            <p>Пожалуйста, не указывайте имена, номера групп, телефон и другие личные данные. До начала анализа вы можете удалить свои ответы прямо здесь.</p>
            <p><a href="/api/consent" target="_blank" rel="noreferrer">Условия участия и обработки ответов</a></p>
            <form className="stack" onSubmit={(event) => { event.preventDefault(); void start(); }}>
              <label className="check-label"><input type="checkbox" required checked={consent} onChange={(event) => setConsent(event.target.checked)} />Я согласен на обработку моих ответов для этого опроса</label>
              <button className="button button-primary" type="submit" disabled={!consent || !!busy}>{busy === "start" ? "Начинаем…" : "Начать интервью"}<Icon name="next" size={17} /></button>
            </form>
          </section>
          : <section className="panel interview-panel" aria-label="Интервью">
            <header className="chat-header">
              <div><span className="row-icon"><Icon name="logo" size={19} /></span><div><strong>AI-интервьюер</strong><small>{question}</small></div></div>
              <div className="steps" aria-hidden="true">{Array.from({ length: session.count }, (_, index) => <span className={index < completedSteps ? "step-done" : index === completedSteps ? "step-current" : ""} key={index} />)}</div>
            </header>
            <div className="transcript" ref={transcript} role="log" aria-live="polite" aria-label="История интервью" tabIndex={0}>
              {session.messages.map((message, index) => <div className={"message message-" + message.role} key={index}>
                <span className="message-author">{message.role === "user" ? "Вы" : "Интервьюер"}</span>
                <p>{session.crisis_contacts ? message.content.replace("\nКонтакты психологической службы: " + session.crisis_contacts, "") : message.content}</p>
              </div>)}
              {busy === "send" && <div className="typing" role="status">Интервьюер готовит ответ…</div>}
            </div>
            {session.status === "active" && <div className="chat-footer">
              {pending ? <div className="stack"><p className="muted">{busy === "send" ? "Отправляем ответ…" : "Ответ ожидает завершения. Повторная отправка продолжит тот же шаг."}</p><div className="actions">
                {retry && <button className="button button-primary" disabled={!!busy} onClick={() => void send(retry)}>Повторить отправку</button>}
                <button className="button" disabled={!!busy} onClick={() => void reloadSession()}>Обновить интервью</button>
              </div></div> : <form onSubmit={submitAnswer}>
                <label htmlFor="answer">Ваш ответ</label>
                <textarea id="answer" placeholder="Напишите ответ" value={draft} onChange={(event) => storeDraft(event.target.value)} onKeyDown={onComposerKeyDown} maxLength={2000} rows={3} ref={composer} required disabled={!!busy} />
                <div className="composer-controls"><span className="muted">{draft.length} / 2000</span><button className="button button-primary" type="submit" disabled={!!busy || !draft.trim()}>Отправить<Icon name="send" size={17} /></button></div>
              </form>}
            </div>}
            {session.status === "review" && <div className="chat-footer">
              <h2>Проверьте резюме</h2>
              {session.summary ? <form className="stack" onSubmit={confirm}>
                <label>Резюме интервью<textarea value={recap} rows={5} maxLength={2000} required onChange={(event) => setRecap(event.target.value)} /></label>
                <label>Как вы оцениваете интервью?<select value={rating} onChange={(event) => setRating(Number(event.target.value))}><option value={0}>Без оценки</option>{[1, 2, 3, 4, 5].map((value) => <option value={value} key={value}>{value} из 5</option>)}</select></label>
                <button className="button button-primary" disabled={!!busy || !recap.trim()}>{busy === "confirm" ? "Подтверждаем…" : "Подтвердить резюме"}</button>
              </form> : showError && !busy ? <button className="button" onClick={() => void finish()}>Подготовить резюме ещё раз</button> : <p role="status">Готовим резюме…</p>}
            </div>}
            {session.status === "confirmed" && <div className="chat-footer completion" role="status"><span className="feature-icon"><Icon name="check" size={24} /></span><div><h2>Спасибо за участие</h2><p>Интервью завершено. Ваши ответы сохранены.</p></div></div>}
            {session.status === "crisis" && <div className="chat-footer crisis" role="status"><h2>Контакты поддержки</h2>{crisisNote && <p>{crisisNote}</p>}<p className="preserve">{session.crisis_contacts || "Контакты поддержки не указаны."}</p></div>}
            <footer className="interview-actions">
              {session.status === "active" && <button className="button button-quiet" disabled={!!pending || !!busy || !!draft.trim()} onClick={() => void send({client_message_id: uuid(), version: session.version, content: "Пропустить вопрос"})}>Пропустить вопрос</button>}
              {session.status === "active" && <button className="button button-quiet" onClick={() => void finish()} disabled={!skipFirst || !!pending || !!busy}>{busy === "finish" ? "Готовим резюме…" : "Завершить интервью"}</button>}
              {session.can_delete && <button className="button button-quiet danger-text" disabled={!!busy} onClick={() => setDeleteConfirm(true)}>Удалить мои ответы</button>}
            </footer>
          </section>}
        {showError && <Notice error>{error}</Notice>}
      </>}
    {deleteConfirm && <Dialog title="Удалить ответы?" onClose={() => !busy && setDeleteConfirm(false)}><p>Интервью и ответы будут удалены без возможности восстановления.</p><div className="actions"><button className="button" disabled={!!busy} onClick={() => setDeleteConfirm(false)}>Отмена</button><button className="button button-danger" disabled={!!busy} onClick={() => void remove()}>{busy === "delete" ? "Удаляем…" : "Удалить ответы"}</button></div></Dialog>}
  </main>;
}
