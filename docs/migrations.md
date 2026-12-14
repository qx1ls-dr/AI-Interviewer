# Миграции БД и импорт SQLite 0.1

## Раздельные схемы

Выполняйте команды из корня проекта. Задайте `IDENTITY_DATABASE_URL` и
`ANALYTICS_DATABASE_URL` для двух разных баз данных. Docker Compose задаёт
эти адреса для своих баз `identity` и `analytics`.

```sh
docker compose run --rm --build backend alembic upgrade head
docker compose run --rm backend alembic current
```

Alembic ведёт свою таблицу `alembic_version` в каждой базе. В `identity`
создаются учётные записи, сеансы сотрудников, владельцы опросов, приглашения,
исходные ответы и аудит. В `analytics` создаются опросы, планы, псевдонимы
интервью, обезличенные реплики, состояния участия, ходы и учёт токенов.
Перед изменениями проверяется, что в базах нет таблиц другого назначения
и что действующая БД аналитики не указана вместо файла SQLite 0.1 с данными.
Повторный `upgrade head` сохраняет данные. Начальная ревизия не поддерживает
`downgrade`, для возврата используется резервная копия.

Для локального запуска с подготовленными URL выполните в `backend/`
`uv run alembic upgrade head`.

## Роли PostgreSQL в Compose

Для нового тома `pgdata` задайте в `.env` три разных случайных пароля из
латинских букв и цифр. `POSTGRES_PASSWORD` нужен для администрирования кластера.
`IDENTITY_DB_PASSWORD` и `ANALYTICS_DB_PASSWORD` принадлежат ролям
`interviewer_identity` и `interviewer_analytics`. Каждая прикладная роль
владеет своей базой и может выполнять миграции в ней. PostgreSQL закрывает
им доступ к другой базе. При инициализации PostgreSQL устанавливает `vector`
в `analytics`. Worker получает адрес только `analytics`. API, очистка и
резервное копирование используют обе прикладные роли.

### Переход со старого тома PostgreSQL

Инициализация ролей выполняется только при создании пустого тома. При
подключении старого тома Compose ожидает новые роли, а проверка готовности
сервиса `db` не пройдёт. Перенос выполняйте вручную на отдельном томе после
проверки согласованной пары резервных копий.

1. Дождитесь завершения задач анализа, остановите запись в обе базы, включая
   запись сторонними клиентами, и сохраните текущий `POSTGRES_PASSWORD`.
   Сгенерируйте два новых пароля для прикладных ролей в `.env`. Выполните
   команды из корня проекта. Путь `backups/pre-isolation` должен быть новым
   и доступным только оператору. Команды используют имя прежнего администратора
   `interviewer`. Если в старом кластере использовалось другое имя, подставьте его.

   ```sh
   docker compose --profile retention --profile backup stop web worker backend retention backup
   docker compose up -d --no-deps db
   docker compose exec -T db sh -ec '
     umask 077
     mkdir /tmp/pre-isolation
     export PGHOST=127.0.0.1 PGUSER=interviewer PGPASSWORD="$POSTGRES_PASSWORD"
     for db in identity analytics; do
       pg_dump -Fc -f "/tmp/pre-isolation/$db.dump" "$db"
       pg_restore -l "/tmp/pre-isolation/$db.dump" >/dev/null
     done
   '
   umask 077
   mkdir -p backups
   mkdir backups/pre-isolation
   docker compose cp db:/tmp/pre-isolation/identity.dump backups/pre-isolation/identity.dump
   docker compose cp db:/tmp/pre-isolation/analytics.dump backups/pre-isolation/analytics.dump
   ```

2. Запустите только PostgreSQL в новом проекте Compose. Перед запуском
   под новым именем убедитесь, что у проекта `ai-interviewer-isolated`
   ещё нет тома `pgdata`. Скопируйте архивы и восстановите их в чистые базы
   под соответствующими прикладными ролями. Установка расширения и выдача
   прав выполняются при создании нового тома.

   ```sh
   docker compose -p ai-interviewer-isolated up -d --wait db
   docker compose -p ai-interviewer-isolated cp backups/pre-isolation/identity.dump db:/tmp/identity.dump
   docker compose -p ai-interviewer-isolated cp backups/pre-isolation/analytics.dump db:/tmp/analytics.dump
   docker compose -p ai-interviewer-isolated exec -T db sh -ec '
     export PGHOST=127.0.0.1
     PGPASSWORD="$IDENTITY_DB_PASSWORD" pg_restore --exit-on-error --single-transaction --no-owner --no-acl --no-comments -U interviewer_identity -d identity /tmp/identity.dump
     PGPASSWORD="$ANALYTICS_DB_PASSWORD" pg_restore --exit-on-error --single-transaction --no-owner --no-acl --no-comments -U interviewer_analytics -d analytics /tmp/analytics.dump
   '
   docker compose -p ai-interviewer-isolated run --rm --build backend alembic upgrade head
   ```

3. Сверьте число записей и доступность нужных данных, проверьте версии Alembic
   и запрет подключения каждой роли к чужой базе. Запускайте API, worker и
   веб-интерфейс нового проекта после проверок. Используйте `-p ai-interviewer-isolated`
   и в последующих командах резервного копирования и очистки. Сохраните старый
   том и согласованную пару архивов на период проверки. Для возврата остановите
   запись в новом проекте и используйте старый том с прежней конфигурацией
   приложения. Если новый проект уже принимал данные, согласуйте их перенос
   перед переключением.

## Одноразовый импорт

Переносите синтетические записи или данные, для которых вуз разрешил перенос
и обработку. Завершение интервью в SQLite 0.1 сохраняется для подсчётов
исторических интервью. Оно не подтверждает согласие респондента.

1. Выполните миграции и создайте активного организатора через интерфейс
   администратора. Используйте новые базы без опросов. Учётные записи и аудит
   их создания могут присутствовать.
2. Остановите запись в старый SQLite и в целевые базы на время переноса.
   В Compose после создания организатора остановите сервисы
   `docker compose stop web worker backend`. Сделайте и проверьте резервные
   копии обеих целевых БД в этом состоянии.
3. Поместите источник и копию в отдельные закрытые каталоги. Каталог для копии
   должен существовать и быть доступен на запись пользователю контейнера
   backend с UID 10001, а исходник и возможные файлы WAL должны быть доступны
   на чтение. Для локального списка идентификаторов задайте
   `BLOCKED_NAMES_CSV` и подключите каталог списка в режиме чтения.
4. Подставьте абсолютные пути к этим каталогам и логин организатора.

```sh
docker compose run --rm -v "/path/to/legacy:/legacy:ro" -v "/path/to/private-backups:/import-backup" backend python -m app.import_legacy --source /legacy/ai_interviewer.sqlite3 --backup /import-backup/legacy.sqlite3 --organizer organizer
```

Локальный эквивалент из `backend/` использует те же переменные окружения.

```sh
uv run python -m app.import_legacy --source /path/to/legacy.sqlite3 --backup /path/to/private-backups/legacy.sqlite3 --organizer organizer
```

Импорт открывает исходник в режиме чтения, создаёт его консистентную копию
средствами SQLite и проверяет её целостность. Путь `--backup` должен быть новым.
Импорт читает копию, назначает новые случайные идентификаторы интервью,
передаёт все опросы указанному организатору и сохраняет их закрытыми.
Исходные пользовательские ответы записываются только в `identity`.
Тексты для `analytics` проходят локальное обезличивание, включая Natasha.
Время сессий и реплик заменяется временем переноса. Приглашения, оценки
и согласия не переносятся. Перед фиксацией сверяются количества опросов,
интервью, реплик и исходных ответов. Команда выводит только эти количества.

### Проверка и восстановление

Проверьте количества после завершения. В интерфейсе организатора должны
появиться закрытые опросы без действующих приглашений. После проверки запустите
сервисы командой `docker compose up -d`.

Обычная ошибка до фиксации откатывает обе транзакции. При ошибке второй
фиксации команда проверяет состояние аналитики и откатывает уже записанную
часть переноса, если аналитика не сохранилась. Оставьте сервисы остановленными,
если процесс прерван или не удалось проверить состояние БД.

Для резервного копирования PostgreSQL непосредственно перед переносом можно
сохранить архивы в каталог из профиля `backup`. Подставьте уникальное имя каталога
и ограничьте доступ к каталогу `backups` на хосте.

```sh
docker compose --profile backup run --rm --entrypoint sh backup -ec '
  umask 077
  mkdir /backup/pre-import
  PGPASSWORD="$IDENTITY_DB_PASSWORD" pg_dump -U interviewer_identity -Fc -f /backup/pre-import/identity.dump identity
  PGPASSWORD="$ANALYTICS_DB_PASSWORD" pg_dump -U interviewer_analytics -Fc -f /backup/pre-import/analytics.dump analytics
  for db in identity analytics; do
    pg_restore -l "/backup/pre-import/$db.dump" >/dev/null
  done
'
```

Если нужен откат после завершения или состояние БД нельзя подтвердить,
восстановите обе предмиграционные копии. Для PostgreSQL восстановите архивы
под прикладными ролями по командам из раздела о переходе со старого тома.
Проверьте восстановленные базы и переключите на
них приложение перед запуском. Для локальных SQLite подключите копии обоих
целевых файлов. Исходная база 0.1 и её резервная копия остаются доступны
для повторного импорта в восстановленные пустые цели.
