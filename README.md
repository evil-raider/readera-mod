# ReadEra Mod — Default Full-Sensor Rotation

Автоматическая сборка модифицированного **ReadEra**, в котором поворот экрана по датчику (`SCREEN_ORIENTATION_FULL_SENSOR`, независимо от системной блокировки поворота) включён **по умолчанию**.

## Что делает патч

В оригинальном ReadEra настройка ориентации (`pref_screen_orientation`) по умолчанию имеет значение `unspecified` (следует системной ориентации и блокировке поворота). Кроме того, через 48 часов неактивности (`ReadActivity` → `onCreate`/`onStart`) приложение автоматически сбрасывает ориентацию обратно на дефолтное значение.

Патч [`scripts/patch_smali.py`](scripts/patch_smali.py):
1. Автоматически извлекает обфусцированные ID строковых ресурсов `pref_screen_orientation`, `unspecified` и `full_sensor` из `resources.arsc` (через `aapt`).
2. Автоматически находит обфусцированный enum ориентации (содержащий `FULL_SENSOR = 0xa` и `UNSPECIFIED = -1`) и класс настроек, где регистрируется `pref_screen_orientation`.
3. Меняет дефолтное значение `pref_screen_orientation` с `unspecified` на `full_sensor` (`ActivityInfo.SCREEN_ORIENTATION_FULL_SENSOR = 10`).
4. Проверяет, что контроллер `setRequestedOrientation` и 48-часовой сброс (`0x30`) на месте (теперь 48-часовой сброс также возвращает `FULL_SENSOR`).

Пользователь по-прежнему может вручную зафиксировать любую ориентацию или выключить поворот по датчику в меню ориентации ReadEra.

## Как обновить на новую версию ReadEra

1. Положите свежий оригинальный `.apks` / `.xapk` / `.apk` в папку `orig/` (удалив старый файл из `orig/`).
2. Закоммитьте и запушьте в `main` (или запустите workflow вручную через **Actions → Build & Release ReadEra Mod → Run workflow**).
3. GitHub Actions автоматически:
   - определит имя приложения и версию из `base.apk`;
   - адаптирует и применит патч без привязки к обфусцированным именам классов и ID ресурсов;
   - пересоберёт, выровняет (`zipalign -p 4`) и подпишет `base.apk` и все `split_*.apk` одним ключом;
   - создаст тег `v<версия>-b<номер_сборки>` и опубликует релиз с файлом `ReadEra-<версия>.apks`.

## Постоянный ключ подписи (опционально)

Чтобы обновлять мод поверх уже установленной версии без переустановки, добавьте в **Settings → Secrets and variables → Actions** секрет:
- `MOD_KEYSTORE_BASE64` — base64 от вашего `.keystore` (опционально также `MOD_KEYSTORE_PASS` и `MOD_KEY_ALIAS`).
