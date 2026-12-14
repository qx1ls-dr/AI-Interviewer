import { lazy, Suspense, useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { api, ApiError, errorText } from "./api";
import type { Config, User } from "./api";
import { Brand, Empty, Icon, Notice } from "./ui";
import { SurveyDetail, SurveyEditor, SurveyList } from "./Surveys";

const Interview = lazy(() => import("./Interview"));
const Results = lazy(() => import("./Results"));
const Admin = lazy(() => import("./Admin"));

function Login({ onLogin }: { onLogin: (user: User) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      onLogin(await api<User>("/auth/login", "POST", {
        username: String(fields.get("username")).trim(),
        password: fields.get("password"),
      }));
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  return <main className="public-shell">
    <Brand />
    <section className="panel login-panel">
      <span className="feature-icon"><Icon name="shield" size={25} /></span>
      <h1>Вход в кабинет</h1>
      <p className="muted">Используйте учётную запись организатора или администратора.</p>
      <form className="stack" onSubmit={submit}>
        <label>Логин<input name="username" required maxLength={64} autoComplete="username" /></label>
        <label>Пароль<input name="password" required type="password" maxLength={128} autoComplete="current-password" /></label>
        {error && <Notice error>{error}</Notice>}
        <button className="button button-primary" type="submit" disabled={busy}>{busy ? "Входим…" : "Войти"}</button>
      </form>
    </section>
  </main>;
}

function Workspace({ path, config, user, children }: { path: string; config: Config; user: User | null; children: ReactNode }) {
  const [error, setError] = useState("");
  const [leaving, setLeaving] = useState(false);
  const section = path.startsWith("/admin") ? "Администрирование" : "Опросы";
  async function logout() {
    setLeaving(true);
    setError("");
    try {
      await api("/auth/logout", "POST");
      window.location.assign("/");
    } catch (reason) {
      setError(errorText(reason));
      setLeaving(false);
    }
  }

  return <div className="workspace">
    <a className="skip-link" href="#main">К содержанию</a>
    <aside className="rail">
      <Brand href="/" />
      <nav aria-label="Разделы кабинета">
        <a href="/" aria-current={section === "Опросы" ? "page" : undefined}><Icon name="grid" size={18} />Опросы</a>
        {user?.role === "admin" && <a href="/admin" aria-current={section === "Администрирование" ? "page" : undefined}><Icon name="shield" size={18} />Администрирование</a>}
      </nav>
      <div className="rail-profile">
        <span className="avatar" aria-hidden="true">{user ? user.username.slice(0, 1).toUpperCase() : <Icon name="spark" size={17} />}</span>
        <span className="profile-text"><strong>{user?.username ?? "Демо-режим"}</strong><small>{user?.role === "admin" ? "Администратор" : user ? "Организатор" : "Тестовые опросы"}</small></span>
        {user && <button className="button button-quiet icon-button" type="button" aria-label="Выйти" onClick={logout} disabled={leaving}><Icon name="logout" size={17} /></button>}
      </div>
    </aside>
    <div className="workspace-body">
      <header className="topbar"><span>Кабинет</span><Icon name="next" size={14} /><strong>{section}</strong></header>
      <main className="workspace-content" id="main">
        {error && <Notice error>{error}</Notice>}
        {config.provider === "fake" && config.auth_required && <Notice>Подключена демонстрационная модель. Используйте синтетические данные.</Notice>}
        <Suspense fallback={<p role="status">Загружаем страницу…</p>}>{children}</Suspense>
      </main>
    </div>
  </div>;
}

export default function App() {
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  const interviewId = /^\/s\/(\d+)$/.exec(path)?.[1];
  const surveyId = /^\/surveys\/(\d+)(?:\/edit)?$/.exec(path)?.[1];
  const resultsId = /^\/results\/(\d+)$/.exec(path)?.[1];
  const [config, setConfig] = useState<Config>();
  const [user, setUser] = useState<User | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [invitationHash, setInvitationHash] = useState(window.location.hash);

  useEffect(() => {
    if (!interviewId) return;
    const changeInvitation = () => setInvitationHash(window.location.hash);
    window.addEventListener("hashchange", changeInvitation);
    return () => window.removeEventListener("hashchange", changeInvitation);
  }, [interviewId]);

  useEffect(() => {
    let live = true;
    async function init() {
      try {
        const settings = await api<Config>("/config");
        if (!live) return;
        if (!interviewId && settings.auth_required) {
          try {
            const account = await api<User>("/auth/me");
            if (live) setUser(account);
          } catch (reason) {
            if (!(reason instanceof ApiError && reason.status === 401)) throw reason;
          }
        }
        if (live) setConfig(settings);
      } catch (reason) {
        if (live) setError(errorText(reason));
      }
    }
    void init();
    return () => { live = false; };
  }, [interviewId, attempt]);

  if (!config) return <main className="public-shell"><Brand />{error
    ? <div className="stack"><Notice error>{error}</Notice><button className="button" type="button" onClick={() => { setError(""); setAttempt(attempt + 1); }}>Повторить</button></div>
    : <p role="status">Загружаем приложение…</p>}</main>;

  if (interviewId) return <Suspense fallback={<main className="public-shell"><Brand /><p role="status">Загружаем интервью…</p></main>}><Interview key={invitationHash} token={invitationHash.slice(1)} surveyId={Number(interviewId)} secure={config.auth_required} demoModel={config.provider === "fake"} /></Suspense>;
  if (config.auth_required && !user) return <Login onLogin={setUser} />;

  let page: ReactNode;
  if (path === "/") page = <SurveyList />;
  else if (path === "/surveys/new") page = <SurveyEditor demo={!config.auth_required} />;
  else if (surveyId && path.endsWith("/edit")) page = <SurveyEditor surveyId={Number(surveyId)} demo={!config.auth_required} />;
  else if (surveyId) page = <SurveyDetail surveyId={Number(surveyId)} demo={!config.auth_required} />;
  else if (resultsId) page = <Results surveyId={Number(resultsId)} demo={!config.auth_required} />;
  else if (path === "/admin" || path === "/admin/users") page = user?.role === "admin"
    ? <Admin version={config.version} />
    : <Empty icon="shield" title="Требуется доступ администратора"><a className="button" href="/">Вернуться к опросам</a></Empty>;
  else page = <Empty title="Страница не найдена"><a className="button" href="/">Вернуться к опросам</a></Empty>;

  return <Workspace path={path} config={config} user={user}>{page}</Workspace>;
}
