import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, errorText } from "./api";
import type { User } from "./api";
import { Dialog, Empty, formatDate, Icon, Notice } from "./ui";

type Usage = {
  survey_id: number; requests: number; tokens: number; errors: number; token_limit: number;
  mean_ms?: number; retries?: number; estimated_rub?: number | null;
};
type AuditEvent = { action: string; survey_id: number; created_at: string };
type Stats = { model: string; provider: string; events: AuditEvent[]; usage: Usage[] };

const auditNames: Record<string, string> = {
  admin_created: "Создан администратор", admin_password_reset: "Изменён пароль администратора",
  login: "Вход", login_failed: "Неудачная попытка входа", logout: "Выход",
  organizer_created: "Создан организатор", organizer_password_reset: "Изменён пароль организатора",
  organizer_enabled: "Доступ организатора восстановлен", organizer_disabled: "Доступ организатора отключён",
  created: "Создан опрос", publish: "Опрос опубликован", close: "Сбор закрыт", archive: "Опрос архивирован",
  invitations: "Выданы приглашения", analysis_started: "Запущен анализ", analysis_ready: "Анализ готов",
  export_pdf: "Выгрузка PDF", export_xlsx: "Выгрузка XLSX", limit: "Изменён лимит",
};
const providerName = (provider: string) => provider === "gigachat" ? "GigaChat" : provider === "fake" ? "Демонстрационная модель" : provider;
const number = new Intl.NumberFormat("ru-RU");
const rubles = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB", maximumFractionDigits: 4 });

export default function Admin({ version }: { version: string }) {
  const [users, setUsers] = useState<User[]>();
  const [stats, setStats] = useState<Stats>();
  const [updatedAt, setUpdatedAt] = useState("");
  const [usersError, setUsersError] = useState("");
  const [statsError, setStatsError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [account, setAccount] = useState<User | "new">();
  const [limit, setLimit] = useState<Usage>();

  useEffect(() => {
    let live = true;
    api<User[]>("/admin/users").then((value) => { if (live) setUsers(value); }).catch((reason) => { if (live) setUsersError(errorText(reason)); });
    api<Stats>("/admin/stats").then((value) => {
      if (!live) return;
      setStats(value);
      setUpdatedAt(new Date().toISOString());
    }).catch((reason) => { if (live) setStatsError(errorText(reason)); });
    return () => { live = false; };
  }, [attempt]);

  async function run(task: () => Promise<void>) {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      await task();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }
  async function saveAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!account) return;
    const fields = new FormData(event.currentTarget);
    await run(async () => {
      const password = String(fields.get("password"));
      if (account === "new") {
        const created = await api<User>("/admin/users", "POST", { username: String(fields.get("username")).trim(), password });
        setUsers((current) => [...(current ?? []), created]);
        setNotice("Учётная запись создана.");
      } else {
        const active = fields.get("active") === "on";
        if (!password && active === account.active) { setAccount(undefined); return; }
        const updated = await api<User>("/admin/users/" + account.id, "PATCH", {
          password: password || undefined, active: active !== account.active ? active : undefined,
        });
        setUsers((current) => current?.map((user) => user.id === updated.id ? updated : user));
        setNotice("Учётная запись обновлена.");
      }
      setAccount(undefined);
    });
  }
  async function saveLimit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!limit) return;
    const value = Number(new FormData(event.currentTarget).get("token_limit"));
    await run(async () => {
      await api("/admin/limits/" + limit.survey_id, "PATCH", { token_limit: value });
      setAttempt((current) => current + 1);
      setLimit(undefined);
      setNotice("Лимит сохранён.");
    });
  }
  function reload() {
    setUsersError("");
    setStatsError("");
    setAttempt((current) => current + 1);
  }

  return <>
    <header className="page-head admin-head"><div><h1>Администрирование</h1><p>Учётные записи, расход токенов и журнал событий.</p></div><button className="button" onClick={reload} disabled={busy}>Обновить данные</button></header>
    {notice && <Notice>{notice}</Notice>}{error && !account && !limit && <Notice error>{error}</Notice>}
    <section className="panel form-section" aria-labelledby="accounts">
      <div className="section-head"><h2 id="accounts">Учётные записи</h2><button className="button button-primary" onClick={() => { setError(""); setAccount("new"); }} disabled={busy || !users}><Icon name="plus" size={17} />Добавить организатора</button></div>
      {usersError ? <Notice error>{usersError}</Notice> : !users ? <p role="status">Загружаем учётные записи…</p> : <ul className="admin-rows">
        {users.map((user) => <li key={user.id}>
          <div><strong>{user.username}</strong><small>{user.role === "admin" ? "Администратор" : "Организатор"}</small></div>
          <span className={"status " + (user.active ? "status-published" : "status-draft")}>{user.active ? "Активна" : "Отключена"}</span>
          {user.role === "organizer" && <button className="button" aria-label={"Изменить учётную запись " + user.username} onClick={() => { setError(""); setAccount(user); }} disabled={busy}>Изменить</button>}
        </li>)}
      </ul>}
    </section>
    <section className="panel form-section" aria-labelledby="usage">
      <div className="section-head"><h2 id="usage">Расход и лимиты</h2><button className="button" disabled={busy || !stats} onClick={() => void run(async () => {
        await api("/admin/check", "POST");
        setNotice("Модель ответила на проверочный запрос.");
      })}>Проверить модель</button></div>
      {statsError ? <Notice error>{statsError}</Notice> : !stats ? <p role="status">Загружаем статистику…</p> : <>
        <p className="analysis-meta"><span>{providerName(stats.provider)}{stats.provider === "gigachat" && " / " + stats.model}</span><span>Версия платформы {version}</span>{updatedAt && <span>Статистика на {formatDate(updatedAt)}</span>}</p>
        {!stats.usage.length ? <Empty icon="chart" title="Пока нет данных по опросам" /> : <ul className="usage-rows">{stats.usage.map((row) => <li key={row.survey_id}>
          {row.survey_id ? <a href={"/surveys/" + row.survey_id}>Опрос №{row.survey_id}</a> : <strong>Генерация до создания опроса и проверка API</strong>}
          <dl><div><dt>Запросы</dt><dd>{number.format(row.requests)}</dd></div><div><dt>Токены</dt><dd>{number.format(row.tokens)}</dd></div><div><dt>Ошибки</dt><dd>{number.format(row.errors)}</dd></div><div><dt>Лимит</dt><dd>{row.token_limit ? number.format(row.token_limit) : "Без лимита"}</dd></div>{row.estimated_rub != null && <div><dt>Оценка стоимости</dt><dd>{rubles.format(row.estimated_rub)}</dd></div>}</dl>
          {row.survey_id > 0 && <button className="button" aria-label={"Изменить лимит опроса " + row.survey_id} onClick={() => { setError(""); setLimit(row); }} disabled={busy}>Изменить лимит</button>}
        </li>)}</ul>}
      </>}
    </section>
    <section className="panel form-section" aria-labelledby="audit">
      <h2 id="audit">Журнал событий</h2>
      {stats && (stats.events.length ? <ul className="audit-rows">
        {stats.events.map((event, index) => <li key={index}><div><strong>{auditNames[event.action] ?? event.action}</strong>{event.survey_id > 0 && <a href={"/surveys/" + event.survey_id}>Опрос №{event.survey_id}</a>}</div><time dateTime={event.created_at}>{formatDate(event.created_at)}</time></li>)}
      </ul> : <p className="muted">Событий пока нет.</p>)}
    </section>
    {account && <Dialog title={account === "new" ? "Добавить организатора" : "Учётная запись " + account.username} onClose={() => !busy && setAccount(undefined)}>
      <form className="stack" onSubmit={saveAccount}>
        {account === "new" && <label>Логин<input name="username" required minLength={3} maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9._\-]{2,63}" autoComplete="off" /><small>От 3 до 64 символов. Латиница, цифры, точка, дефис и подчёркивание.</small></label>}
        <label>{account === "new" ? "Пароль" : "Новый пароль"}<input name="password" type="password" required={account === "new"} minLength={12} maxLength={128} autoComplete="new-password" /><small>{account === "new" ? "Не менее 12 символов." : "Оставьте пустым, если пароль менять не нужно."}</small></label>
        {account !== "new" && <label className="check-label"><input name="active" type="checkbox" defaultChecked={account.active} />Учётная запись активна</label>}
        {error && <Notice error>{error}</Notice>}
        <div className="actions"><button className="button" type="button" disabled={busy} onClick={() => setAccount(undefined)}>Отмена</button><button className="button button-primary" disabled={busy}>{busy ? "Сохраняем…" : "Сохранить"}</button></div>
      </form>
    </Dialog>}
    {limit && <Dialog title={"Лимит опроса №" + limit.survey_id} onClose={() => !busy && setLimit(undefined)}>
      <form className="stack" onSubmit={saveLimit}>
        <label>Лимит токенов<input name="token_limit" type="number" min={0} max={1000000000} defaultValue={limit.token_limit} required /><small>Ноль сбрасывает индивидуальный лимит до общего значения системы.</small></label>
        {error && <Notice error>{error}</Notice>}
        <div className="actions"><button className="button" type="button" disabled={busy} onClick={() => setLimit(undefined)}>Отмена</button><button className="button button-primary" disabled={busy}>{busy ? "Сохраняем…" : "Сохранить"}</button></div>
      </form>
    </Dialog>}
  </>;
}
