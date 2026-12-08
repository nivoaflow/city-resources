@echo off

rem Scheduled refresh for City Resources. Usage: refresh.cmd daily | weekly | monthly

rem Daily  : shelter occupancy only (the City publishes it every day), then rebuild.

rem Weekly : re-collect all sources, merge, read new hours, descriptions and intake notes from agency sites, rebuild dashboard.

rem Monthly: full employer-board crawl and dead-website check (all Ontario), then rebuild.

rem Keyed APIs (Adzuna, Jooble) reuse their cached results unless *_REFRESH=1 in .env, so no paid calls are spent.

setlocal

cd /d "%~dp0"

set PY="C:\Users\vince\AppData\Local\Programs\Python\Python312\python.exe"

set LOG=data\refresh.log

echo ===== %date% %time% refresh %1 ===== >> %LOG%

if /i "%1"=="monthly" goto monthly

if /i "%1"=="daily" goto daily



%PY% -I collect.py --ats-known >> %LOG% 2>&1

%PY% -I normalize.py >> %LOG% 2>&1

%PY% -I enrich_hours.py >> %LOG% 2>&1
%PY% -I enrich_about.py >> %LOG% 2>&1
%PY% -I enrich_geo.py >> %LOG% 2>&1
%PY% -I enrich_forms.py >> %LOG% 2>&1

%PY% -I normalize.py >> %LOG% 2>&1

%PY% -I build_dashboard.py >> %LOG% 2>&1
%PY% -I review_submissions.py purge >> %LOG% 2>&1
rem copy the new database to the Unraid server (toronto.lazypandas.net)
call "%~dp0deploy\sync_to_server.cmd" >> %LOG% 2>&1

goto end



:daily

%PY% -I collect.py --only tor_shelter_occupancy >> %LOG% 2>&1

%PY% -I normalize.py >> %LOG% 2>&1
call "%~dp0deploy\sync_to_server.cmd" >> %LOG% 2>&1

rem copy what exists only on the server (wait history, what people sent) to data\server_backup, 14 days kept
%PY% -I backup_server.py >> %LOG% 2>&1

goto end



:monthly

rem emergency departments: names, addresses and which wait source is which (the waits themselves the site fetches)
%PY% -I build_er_sites.py >> %LOG% 2>&1
if exist "Z:\appdata\city-resources-src\portal" copy /y "%~dp0portal\er_sites.json" "Z:\appdata\city-resources-src\portal\" >> %LOG% 2>&1

%PY% -I collect.py --only ats_boards --ats-full >> %LOG% 2>&1

%PY% -I normalize.py >> %LOG% 2>&1
call "%~dp0deploy\sync_to_server.cmd" >> %LOG% 2>&1

%PY% -I check_links.py --gap 15 >> %LOG% 2>&1

%PY% -I check_links.py --opportunities --gap 15 >> %LOG% 2>&1

%PY% -I normalize.py >> %LOG% 2>&1

%PY% -I build_dashboard.py >> %LOG% 2>&1
call "%~dp0deploy\sync_to_server.cmd" >> %LOG% 2>&1

rem websites to read: new listings, and sites last read over 180 days ago (fetched now; a person reads them later:
rem   python -I check_sites.py todo, then batch N, answers in data\site_checks\answers.jsonl)
%PY% -I check_sites.py collect --limit 400 --stale-days 180 >> %LOG% 2>&1
%PY% -I check_sites.py todo >> %LOG% 2>&1



:end

echo ===== %date% %time% done ===== >> %LOG%

endlocal

