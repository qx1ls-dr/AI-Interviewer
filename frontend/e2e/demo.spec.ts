import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import type { Turn } from "../src/api";
import {
  answerQuestion,
  answers,
  closeSurvey,
  createSurvey,
  expectNoHorizontalOverflow,
  questions,
  startInterview,
  transcript,
} from "./fixtures";

test("Генерация вопросов через локальный прокси без PUBLIC_ORIGIN", async ({ page }) => {
  await page.goto("/surveys/new");
  const section = page.getByRole("region", { name: "Основные вопросы" });
  const generate = section.getByRole("button", { name: "Сгенерировать вопросы" });
  await generate.click();
  await expect(section.getByRole("alert")).toContainText("Укажите цель опроса");
  await page.getByRole("textbox", { name: "Цель опроса" }).fill("Улучшить практикум");
  const pending = page.waitForResponse((response) =>
    response.url().endsWith("/api/surveys/generate-plan") && response.request().method() === "POST"
  );
  await generate.click();
  const response = await pending;
  expect(response.status()).toBe(200);
  const { questions } = await response.json() as { questions: string[] };
  expect(questions.length).toBeGreaterThanOrEqual(3);
  expect(questions.length).toBeLessThanOrEqual(5);
  for (const [i, question] of questions.entries()) {
    await expect(section.getByRole("textbox", { name: `Вопрос ${i + 1}` })).toHaveValue(question);
  }
  await expect(section.getByRole("alert")).toHaveCount(0);
  const denied = await page.request.post("/api/surveys/generate-plan", {
    headers: { Origin: "https://foreign.example" }, data: { goal: "Проверка источника" },
  });
  expect(denied.status()).toBe(403);
});

test("Демо: от создания опроса до выгрузки отчёта после сбоя связи", async ({ page, context }, testInfo) => {
  const title = testInfo.project.name === "demo-mobile" ? "Опрос на смартфоне" : "Опрос на компьютере";
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Опросы", exact: true })).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await createSurvey(page, title);
  await expectNoHorizontalOverflow(page);

  const surveyUrl = page.url();
  const surveyId = new URL(surveyUrl).pathname.split("/").at(-1);
  const interviewUrl = await page.getByRole("textbox", { name: "Ссылка на интервью" }).inputValue();
  await page.getByRole("button", { name: "Показать QR" }).click();
  const qr = page.getByRole("dialog", { name: "QR-код опроса" });
  await expect(qr.getByLabel("QR-код опроса", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(qr).toBeHidden();

  const participant = await context.newPage();
  await participant.goto(interviewUrl);
  await expect(participant.getByRole("heading", { name: title, exact: true })).toBeVisible();
  await expectNoHorizontalOverflow(participant);
  await startInterview(participant);

  // Сервер получает ответ, но браузер теряет подтверждение и повторяет тот же ход.
  const sentTurns: Turn[] = [];
  let firstTurnStatus: number | undefined;
  const messageRoute = "**/api/sessions/*/messages";
  participant.on("request", (request) => {
    if (request.method() === "POST" && /\/api\/sessions\/\d+\/messages$/.test(request.url())) {
      sentTurns.push(request.postDataJSON() as Turn);
    }
  });
  await participant.route(messageRoute, async (route) => {
    const stored = await route.fetch();
    firstTurnStatus = stored.status();
    await route.abort("failed");
  }, { times: 1 });
  await answerQuestion(participant, 0, true);
  const retry = participant.getByRole("button", { name: "Повторить отправку" });
  await expect(participant.getByRole("alert")).toContainText("Нет связи с сервером");
  await expect(retry).toBeEnabled();
  expect(firstTurnStatus).toBe(200);
  await retry.click();
  await expect(transcript(participant).getByText(questions[1], { exact: true })).toBeVisible();
  expect(sentTurns).toHaveLength(2);
  expect(sentTurns[1]).toEqual(sentTurns[0]);
  await expect(transcript(participant).getByText(answers[0], { exact: true })).toHaveCount(1);

  await participant.reload();
  await expect(transcript(participant).getByText(questions[1], { exact: true })).toBeVisible();
  await expect(transcript(participant).getByText(answers[0], { exact: true })).toHaveCount(1);
  await expectNoHorizontalOverflow(participant);
  await answerQuestion(participant, 1);
  await answerQuestion(participant, 2);
  await expect(participant.getByRole("heading", { name: "Спасибо за участие" })).toBeVisible();
  await participant.reload();
  await expect(participant.getByRole("heading", { name: "Спасибо за участие" })).toBeVisible();

  await page.getByRole("link", { name: "Результаты", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Результаты опроса" })).toBeVisible();
  await page.getByRole("button", { name: "Проанализировать", exact: true }).click();
  await expect(page.getByText(/Это предварительный просмотр/)).toBeVisible();
  await expect(page.getByRole("button", { name: "PDF", exact: true })).toHaveCount(0);

  await page.getByRole("link", { name: "К опросу", exact: true }).click();
  await closeSurvey(page);
  await page.getByRole("link", { name: "Результаты", exact: true }).click();
  await page.getByRole("button", { name: "Проанализировать", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Темы и выводы" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Практические занятия", exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Охват опроса" })).toContainText(/Завершённые интервью\s*1/);
  await expectNoHorizontalOverflow(page);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Темы и выводы" })).toBeVisible();

  for (const [format, signature] of [["PDF", "%PDF-"], ["XLSX", "PK\x03\x04"]]) {
    const downloading = page.waitForEvent("download");
    await page.getByRole("button", { name: format, exact: true }).click();
    const download = await downloading;
    expect(download.suggestedFilename()).toBe(`survey-${surveyId}.${format.toLowerCase()}`);
    const bytes = await readFile(await download.path());
    expect(bytes.subarray(0, signature.length).toString()).toBe(signature);
  }
});
