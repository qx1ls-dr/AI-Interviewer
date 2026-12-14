import { expect } from "@playwright/test";
import type { Page } from "@playwright/test";

export const testAdmin = { username: "playwright-admin", password: "Playwright-fixture-only-7uB" };

export const questions = [
  "Что помогало решать задачи?",
  "Каких материалов вам не хватало?",
  "Что вы предложили бы улучшить?",
];

export const answers = [
  "Практические примеры помогали разбирать упражнения по шагам.",
  "Не хватает упражнений с разбором для самостоятельной практики.",
  "Я бы добавил больше практических задач разной сложности.",
];

export async function createSurvey(page: Page, title: string, protectedMode = false) {
  await page.getByRole("link", { name: "Создать опрос", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Новый опрос" })).toBeVisible();
  await page.getByRole("textbox", { name: "Название", exact: true }).fill(title);
  await page.getByRole("textbox", { name: "Курс", exact: true }).fill("Практикум");
  await page.getByRole("textbox", { name: "Цель опроса" }).fill("Улучшить материалы практикума.");
  for (const [index, question] of questions.entries()) {
    await page.getByRole("textbox", { name: `Вопрос ${index + 1}`, exact: true }).fill(question);
  }
  await page.getByRole("combobox", { name: "Уточнений на вопрос" }).selectOption("0");
  await page.getByRole("button", { name: protectedMode ? "Сохранить черновик" : "Сохранить опрос" }).click();
  await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
}

export async function closeSurvey(page: Page) {
  await page.getByRole("button", { name: "Закрыть сбор ответов", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Закрыть сбор ответов?" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Закрыть сбор ответов", exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("Сбор ответов закрыт.", { exact: true })).toBeVisible();
}

export function transcript(page: Page) {
  return page.getByRole("log", { name: "История интервью" });
}

export async function startInterview(page: Page) {
  const start = page.getByRole("button", { name: "Начать интервью" });
  await expect(start).toBeDisabled();
  await page.getByRole("checkbox", { name: /согласен на обработку/ }).check();
  await start.click();
  await expect(transcript(page).getByText(questions[0], { exact: true })).toBeVisible();
}

export async function answerQuestion(page: Page, index: number, withKeyboard = false) {
  await expect(transcript(page).getByText(questions[index], { exact: true })).toBeVisible();
  const composer = page.getByRole("textbox", { name: "Ваш ответ", exact: true });
  await composer.fill(answers[index]);
  if (withKeyboard) await composer.press("Control+Enter");
  else await page.getByRole("button", { name: "Отправить", exact: true }).click();
}

export async function confirmInterview(page: Page) {
  await expect(page.getByRole("heading", { name: "Проверьте резюме" })).toBeVisible();
  const recap = page.getByRole("textbox", { name: "Резюме интервью" });
  await expect(recap).toHaveValue(/\S/);
  await recap.fill("Практические примеры помогают, дополнительных упражнений не хватает.");
  await page.getByRole("combobox", { name: "Как вы оцениваете интервью?" }).selectOption("5");
  await page.getByRole("button", { name: "Подтвердить резюме" }).click();
  await expect(page.getByRole("heading", { name: "Спасибо за участие" })).toBeVisible();
}

export async function expectNoHorizontalOverflow(page: Page) {
  await expect.poll(() => page.evaluate(() => ({
    viewport: document.documentElement.clientWidth,
    document: document.documentElement.scrollWidth,
  }))).toEqual({ viewport: page.viewportSize()!.width, document: page.viewportSize()!.width });
}
