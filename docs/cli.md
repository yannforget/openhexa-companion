# CLI reference

Summary of every `hexa` command. Run `hexa <command> --help` for full option details,
or see the [README](../README.md#in-a-terminal-or-coding-agent-the-hexa-cli) to install
and configure `hexa`.

- [Conventions](#conventions)
- [hexa auth](#hexa-auth)
- [hexa workspace](#hexa-workspace)
- [hexa search](#hexa-search)
- [hexa datasets](#hexa-datasets)
- [hexa files](#hexa-files)
- [hexa database](#hexa-database)
- [hexa queries](#hexa-queries)
- [hexa connections](#hexa-connections)
- [hexa pipelines](#hexa-pipelines)
- [hexa runs](#hexa-runs)
- [hexa local](#hexa-local)
- [hexa webapps](#hexa-webapps)

## Conventions

- **Root options:** `hexa --version` (show CLI version) and `hexa --env-file FILE`
  (default `.env`).
- **Every command:** `--help` and `--json` (`HEXA_JSON=1` enables JSON by default,
  printing errors on stderr as `{"error": {"type", "message"}}`).
- **Common options:** `-n/--limit`, `--version`, `-o/--output`, `--force`,
  `-m/--message`, `-d/--description`, `-y/--yes`.
- **Exit codes:** `1` error, `2` usage error, `3` not found, `4` permission denied or
  rejected token, `5` pipeline run did not succeed.

## hexa auth

| Command | Description | Options |
| --- | --- | --- |
| `login [URL]` | Sign in via browser OAuth, or save a session with `--workspace` and `--token` | `--name`, `--no-browser`, `--workspace`, `--token` |
| `status [URL]` | Show saved Companion logins, sessions, and connected workspaces | |
| `logout [URL]` | Revoke saved Companion logins and clear any saved temporary session | |

## hexa workspace

| Command | Description | Options |
| --- | --- | --- |
| `show` | Show workspace details, homepage, and check configuration | |
| `update` | Update the workspace homepage | `--homepage` |

## hexa search

| Command | Description | Options |
| --- | --- | --- |
| `hexa search [QUERY]...` | Search datasets, pipelines, webapps, saved queries, and tables | `--type`, `--limit` |

## hexa datasets

`DATASET` is a dataset slug, or `WORKSPACE/SLUG` for a shared dataset.

| Command | Description | Options |
| --- | --- | --- |
| `list` | List workspace and shared datasets | `--limit` |
| `show DATASET` | Show description, attributes, and newest versions | |
| `versions DATASET` | List versions of a dataset, newest first | `--limit` |
| `files DATASET` | List files in a dataset version | `--version`, `--limit` |
| `read DATASET PATH` | Print a dataset file to stdout | `--version` |
| `download DATASET [PATHS]...` | Download version files | `--version`, `--output`, `--force` |
| `urls DATASET [PATHS]...` | Print signed download URLs for version files | `--version`, `--limit` |
| `create NAME [SOURCES]...` | Create a dataset and print its slug | `--version`, `--description`, `--message` |
| `publish DATASET SOURCES...` | Publish files as a new dataset version | `--version`, `--message` |
| `update DATASET` | Update name, description, or custom attributes | `--name`, `--description`, `--set-attr`, `--delete-attr` |
| `delete DATASET` | Delete a dataset, or one version with `--version` | `--version`, `--yes` |

## hexa files

| Command | Description | Options |
| --- | --- | --- |
| `list [DIRECTORY]` | List workspace files and folders | `--recursive`, `--limit` |
| `read PATH` | Print a workspace file to stdout | |
| `download PATHS...` | Download workspace files or directories | `--output`, `--force` |
| `upload SOURCES...` | Upload local files or directories to workspace files | `--to`, `--force` |
| `delete PATH` | Delete a file or directory | `--yes` |

## hexa database

| Command | Description | Options |
| --- | --- | --- |
| `tables` | List workspace PostgreSQL tables | `--limit` |
| `show TABLE` | Show a table's row count and columns | |
| `query [SQL]` | Run a read-only SQL query over the OpenHEXA API | `--file`, `--limit` |
| `exec COMMAND...` | Run a local client (such as `psql`) with `PG*` variables set | `--write` |

## hexa queries

| Command | Description | Options |
| --- | --- | --- |
| `list` | List saved Data Studio SQL queries | `--limit` |
| `show QUERY` | Show a saved query and its SQL | |
| `create NAME FILE` | Save SQL from a file (or `-` for stdin) | `--description`, `--shared` |

## hexa connections

| Command | Description | Options |
| --- | --- | --- |
| `list` | List workspace connections (secrets hidden) | `--limit` |
| `show CONNECTION` | Show connection fields (secrets hidden by default) | `--show-secrets` |

## hexa pipelines

| Command | Description | Options |
| --- | --- | --- |
| `list` | List workspace pipelines | `--last-run-status`, `--limit` |
| `show PIPELINE` | Show a pipeline, version, and parameters | `--version` |
| `versions PIPELINE` | List deployed versions, newest first | `--limit` |
| `download PIPELINE` | Download the source code of a pipeline version | `--version`, `--output`, `--force` |
| `create NAME [SOURCE]` | Create a pipeline from a local directory and print its code | `--description`, `--version`, `--message`, `--link` |
| `publish PIPELINE [SOURCE]` | Deploy a directory as a new pipeline version | `--version`, `--message`, `--link` |
| `update PIPELINE` | Update name, description, schedule, or default parameters | `--name`, `--description`, `--schedule`, `--no-schedule`, `--version`, `--param`, `--params-file` |
| `run PIPELINE` | Start a pipeline run on OpenHEXA and print its ID | `--version`, `--param`, `--params-file`, `--wait` |
| `delete PIPELINE` | Delete a pipeline, or one version with `--version` | `--version`, `--yes` |

## hexa runs

| Command | Description | Options |
| --- | --- | --- |
| `list PIPELINE` | List runs of a pipeline, newest first | `--limit` |
| `show RUN_ID` | Show run status, parameters, messages, and outputs | |
| `logs RUN_ID` | Print or stream run logs | `--follow` |
| `stop RUN_ID` | Stop a running pipeline | |

## hexa local

Manage local workspace copies in `.hexa/workspace/` and run pipelines locally. See
[Local pipeline runs](local-runs.md).

| Command | Description | Options |
| --- | --- | --- |
| `pull ITEMS...` | Copy files, dataset versions, or connections into `.hexa/workspace/` | `--scaffold`, `--force` |
| `status` | Show what `.hexa/workspace/` holds | |
| `clean [ITEM]` | Remove one item or the whole `.hexa/workspace/` folder | `--yes` |
| `run [SOURCE]` | Run a pipeline locally in its container image | `--param`, `--params-file`, `--image`, `--engine`, `--ignore-local`, `--allow-remote-writes`, `--dry-run` |

## hexa webapps

| Command | Description | Options |
| --- | --- | --- |
| `list` | List workspace webapps | `--limit` |
| `show WEBAPP` | Show a webapp, served files, and latest versions | |
| `versions WEBAPP` | List static webapp versions, newest first | `--limit` |
| `download WEBAPP` | Download files of a static webapp | `--version`, `--output`, `--force` |
| `create NAME [SOURCE]` | Create a static webapp from a directory and print its slug | `--description`, `--public`, `--scope` |
| `publish WEBAPP [SOURCE]` | Publish a directory as a new live version | `--message` |
| `delete WEBAPP` | Delete a webapp | `--yes` |
