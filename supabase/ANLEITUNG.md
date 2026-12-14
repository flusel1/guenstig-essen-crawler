# Supabase einrichten (einmalig, ca. 15 Minuten)

1. Auf [supabase.com/dashboard](https://supabase.com/dashboard) „New project“ anlegen.
   Name: `guenstig-essen`, Region: eine EU-Region, z. B. Frankfurt oder Irland (wegen DSGVO),
   ein Datenbank-Passwort erzeugen lassen und sicher ablegen. Plan: Free.
2. Links „SQL Editor“ öffnen, „New query“, den kompletten Inhalt von
   `supabase/schema.sql` einfügen und „Run“ klicken. Es sollte „Success“ erscheinen.
   (Wer das Schema vor dem 9.12. abends eingespielt hat: zusätzlich `supabase/rechte.sql` ausführen.)
3. Links „Project Settings“ → „API Keys“ bzw. „Data API“. Dort findest du:
   - **API URL** (z. B. `https://abcd1234.supabase.co`)
   - **Publishable key** (`sb_publishable_...`, darf in die App, erlaubt nur Lesen)
   - **Secret key** (`sb_secret_...`, geheim, darf NUR zu GitHub)
   (Ältere Projekte zeigen statt dessen „anon“ und „service_role“, die gehen genauso.)
4. In GitHub unter Repo → Settings → Secrets and variables → Actions zwei Secrets anlegen:
   - `SUPABASE_URL` = API URL
   - `SUPABASE_SERVICE_KEY` = Secret key
5. Für die App auf deinem Rechner: `app/supabase.env.example` nach `app/supabase.env`
   kopieren, API URL und **Publishable key** eintragen. Die Datei wird nicht hochgeladen.
   App starten mit:
   ```
   cd app
   flutter run --dart-define-from-file=supabase.env
   ```

Danach füllt der Crawler jeden Morgen die Datenbank. In der App oben rechts
„Live (München und Köln)“ wählen.

Weitere Stadt aufnehmen: im SQL Editor
`insert into regions values ('Hamburg', 53.5511, 9.9937, 10);`
und in `app/lib/main.dart` bei `coveredCities` ergänzen.
