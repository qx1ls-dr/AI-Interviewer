import { expect, test } from "@playwright/test";
import {
  answerQuestion,
  answers,
  closeSurvey,
  confirmInterview,
  createSurvey,
  questions,
  startInterview,
  testAdmin,
  transcript,
} from "./fixtures";

test("Защищённый режим: вход, публикация, привязка приглашения и порог результатов", async ({ page, browser }) => {
  const title = "Защищённый практикум";
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Вход в кабинет" })).toBeVisible();
  await page.getByLabel("Логин", { exact: true }).fill(testAdmin.username);
  await page.getByLabel("Пароль", { exact: true }).fill(testAdmin.password);
  await page.getByRole("button", { name: "Войти", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Опросы", exact: true })).toBeVisible();

  await createSurvey(page, title, true);
  await expect(page.getByText("Черновик", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Опубликовать", exact: true }).click();
  const publish = page.getByRole("dialog", { name: "Опубликовать опрос?" });
  await expect(publish).toBeVisible();
  await publish.getByRole("button", { name: "Опубликовать", exact: true }).click();
  await expect(page.getByText("Опрос опубликован.", { exact: true })).toBeVisible();
  await page.getByRole("spinbutton", { name: "Количество", exact: true }).fill("2");
  await page.getByRole("button", { name: "Создать приглашения", exact: true }).click();
  const links = page.getByRole("textbox", { name: /^Ссылка приглашения \d+$/ });
  await expect(links).toHaveCount(2);
  const inviteUrl = await links.nth(0).inputValue();
  const unusedUrl = await links.nth(1).inputValue();
  const noTokenUrl = inviteUrl.split("#")[0];
  expect(new URL(inviteUrl).hash).toMatch(/^#[\w-]{32,128}$/);

  // У организатора и каждого участника отдельное хранилище браузера.
  const participant = await browser.newPage();
  const anotherParticipant = await browser.newPage();
  try {
    await participant.goto(noTokenUrl);
    await expect(participant.getByRole("heading", { name: "Интервью недоступно" })).toBeVisible();
    await expect(participant.getByRole("alert")).toContainText("нужна действующая ссылка-приглашение");
    await participant.goto(inviteUrl);
    await startInterview(participant);
    await answerQuestion(participant, 0);
    await expect(transcript(participant).getByText(questions[1], { exact: true })).toBeVisible();

    await participant.reload();
    await expect(transcript(participant).getByText(answers[0], { exact: true })).toHaveCount(1);
    await anotherParticipant.goto(inviteUrl);
    await expect(anotherParticipant.getByRole("alert")).toContainText("Приглашение недействительно или уже использовано");
    await answerQuestion(participant, 1);
    await answerQuestion(participant, 2);
    await confirmInterview(participant);

    await page.getByRole("link", { name: "Результаты", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Опрос ещё открыт" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Проанализировать", exact: true })).toHaveCount(0);
    await page.getByRole("link", { name: "Перейти к опросу" }).click();
    await closeSurvey(page);
    await page.getByRole("link", { name: "Результаты", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Пока недостаточно интервью" })).toBeVisible();
    await expect(page.getByText("Для отчёта нужно не менее 5 завершённых интервью.", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Проанализировать", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "PDF", exact: true })).toHaveCount(0);

    await anotherParticipant.goto(unusedUrl);
    await expect(anotherParticipant.getByRole("alert")).toContainText("Приём ответов закрыт");
  } finally {
    await participant.close();
    await anotherParticipant.close();
  }
});
