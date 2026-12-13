"""Seed a new bot from the launching node's model configuration, inside its private staging directory."""
import fcntl
import json
import os
import re
import stat
import tempfile
import tomllib
from pathlib import Path

import tomli_w
import yaml
from dotenv import dotenv_values

from agent_skills import hermes_list


def _read(path, parse):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError()
            data = stream.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            raise ValueError()
        result = parse(data.decode("utf-8-sig")) or {}
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, yaml.YAMLError):
        raise ValueError(f"无法读取主机 {path.name}，请检查配置格式与权限") from None


def _write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(data)


def _pick(mapping, keys):
    return {key: mapping[key] for key in keys if key in mapping}


def _codex(source, target):
    cfg = _read(source / "config.toml", tomllib.loads)
    keys = ("model", "model_provider", "model_reasoning_effort", "model_verbosity",
            "cli_auth_credentials_store", "forced_login_method", "forced_chatgpt_workspace_id")
    seed = _pick(cfg, keys)
    profile = cfg.get("profile")
    providers = {cfg.get("model_provider")}
    if isinstance(profile, str) and re.fullmatch(r"[\w.-]+", profile) and profile not in (".", ".."):
        overrides = _pick(cfg.get("profiles", {}).get(profile, {}), keys)
        layer = _read(source / (profile + ".config.toml"), tomllib.loads)
        if overrides:
            seed["profiles"] = {profile: overrides}
        if overrides or layer:
            seed["profile"] = profile
        providers.add(overrides.get("model_provider"))
        if layer:
            selected = _pick(layer, keys)
            route = layer.get("model_provider", overrides.get("model_provider", cfg.get("model_provider")))
            providers.add(route)
            if route in layer.get("model_providers", {}):
                selected["model_providers"] = {route: layer["model_providers"][route]}
            _write(target / (profile + ".config.toml"), tomli_w.dumps(selected))
    routes = _pick(cfg.get("model_providers", {}), sorted(p for p in providers if isinstance(p, str)))
    if routes:
        seed["model_providers"] = routes
    if seed:
        _write(target / "config.toml", tomli_w.dumps(seed))
    if (source / "auth.json").is_file() and seed.get("cli_auth_credentials_store") != "keyring":
        for name in ("auth.json", "auth.lock", "auth.json.lock"):
            (target / name).symlink_to(source / name)


def _claude(source, target):
    cfg = _read(source / "settings.json", json.loads)
    seed = _pick(cfg, ("model", "availableModels", "modelOverrides", "apiKeyHelper",
                       "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh"))
    env = cfg.get("env", {})
    provider_vars = {"ANTHROPIC_API_KEY","ANTHROPIC_AUTH_TOKEN","ANTHROPIC_BASE_URL","ANTHROPIC_MODEL",
                     "ANTHROPIC_CUSTOM_HEADERS","CLAUDE_CODE_OAUTH_TOKEN","CLAUDE_CODE_USE_BEDROCK",
                     "CLAUDE_CODE_USE_VERTEX","CLAUDE_CODE_USE_FOUNDRY","AWS_PROFILE","AWS_REGION",
                     "ANTHROPIC_VERTEX_PROJECT_ID","CLOUD_ML_REGION","ANTHROPIC_FOUNDRY_RESOURCE",
                     "ANTHROPIC_BEDROCK_BASE_URL","ANTHROPIC_VERTEX_BASE_URL","ANTHROPIC_FOUNDRY_BASE_URL"}
    chosen = {k:v for k,v in env.items() if k in provider_vars or k.startswith("ANTHROPIC_DEFAULT_")}
    if chosen:
        seed["env"] = chosen
    if seed:
        _write(target / "settings.json", json.dumps(seed, ensure_ascii=False))


def _kimi(source, target):
    cfg = _read(source / "config.toml", tomllib.loads)
    seed = _pick(cfg, ("default_model", "default_thinking", "thinking", "secondary_model"))
    secondary = cfg.get("secondary_model") or {}
    model_names = {cfg.get("default_model"), secondary.get("default_model"), *(secondary.get("models") or {})}
    all_models = cfg.get("models", {})
    models = {name: value for name, value in all_models.items() if name in model_names}
    if models:
        seed["models"] = models
    provider_names = {m.get("provider") for m in models.values()}
    provider_names.update(m.partition("/")[0] for m in model_names if isinstance(m, str) and "/" in m)
    providers = {k:v for k,v in cfg.get("providers", {}).items() if k in provider_names}
    if providers:
        seed["providers"] = providers
    if seed:
        _write(target / "config.toml", tomli_w.dumps(seed))
    # The OAuth writer atomically renames token files and takes a per-account
    # lock under oauth/. Both paths must refer to the node's store on every Chat.
    uses_oauth = any(p.get("oauth") for p in providers.values())
    managed = providers.get("kimi-code", {})
    implicit_managed = "kimi-code" in provider_names or not cfg.get("default_model")
    if implicit_managed and not (managed.get("api_key") or managed.get("api_key_env")):
        uses_oauth = uses_oauth or (source / "credentials/kimi-code.json").is_file()
    if uses_oauth and os.environ.get("TMUXWEB_KIMI_SHARE_CREDENTIALS") != "0" and (source / "credentials").is_dir():
        (source / "oauth").mkdir(mode=0o700, exist_ok=True)
        for directory in ("credentials", "oauth"):
            (target / directory).symlink_to(source / directory, target_is_directory=True)
        if (source / "device_id").is_file():
            (target / "device_id").symlink_to(source / "device_id")


def _hermes(source, target):
    cfg = _read(source / "config.yaml", yaml.safe_load)
    model = cfg.get("model")
    if not model:
        return
    seed = {"model":model}
    route = str(model.get("provider", "") if isinstance(model, dict) else "").lower()
    name = route.removeprefix("custom:")
    entries = []
    for key, entry in (cfg.get("providers") or {}).items():
        if str(key).lower() in (name, route) and isinstance(entry, dict):
            seed["providers"] = {key:entry}
            entries.append(entry)
            break
    for entry in cfg.get("custom_providers") or []:
        if isinstance(entry, dict) and str(entry.get("name","")).lower() == name:
            seed["custom_providers"] = [entry]
            entries.append(entry)
            break
    _write(target / "config.yaml", yaml.safe_dump(seed, allow_unicode=True, sort_keys=False))
    # Native named profiles already consult the node's OAuth store. For .env routes
    # carry only variable names used by the selected endpoint or its built-in provider.
    names = set(re.findall(r"\$\{([A-Za-z_][A-Za-z_0-9]*)\}", json.dumps(seed)))
    if isinstance(model, dict):
        entries.append(model)
    for entry in entries:
        if isinstance(entry.get("key_env"), str):
            names.add(entry["key_env"])
    if re.fullmatch(r"[a-z][a-z0-9_-]*", route):
        names.add(route.upper().replace("-", "_") + "_API_KEY")
    names.update({"kimi-coding": ("KIMI_API_KEY", "KIMI_CODE_API_KEY"),
                  "anthropic": ("ANTHROPIC_AUTH_TOKEN",),
                  "google": ("GEMINI_API_KEY",), "gemini": ("GOOGLE_API_KEY",)}.get(route, ()))
    if names and (source / ".env").is_file():
        values = dotenv_values(source / ".env", interpolate=False)
        lines = []
        for key in sorted(names):
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) and values.get(key):
                value = values[key].replace("\\", "\\\\").replace("'", "\\'")
                lines.append(f"{key}='{value}'\n")
        if lines:
            _write(target / ".env", "".join(lines))


def inherit_tools(source, target, skills, mcp):
    """Import selected tools without replacing Bot-specific entries."""
    if not (skills or mcp):
        return
    host = _read(source / "config.yaml", yaml.safe_load)
    config = target / "config.yaml"
    bot = _read(config, yaml.safe_load)
    additions = {}
    if skills and ((source / "skills").is_dir() or host.get("skills")):
        rules = host.get("skills") or {}
        local = bot.get("skills") or {}
        dirs = [*hermes_list(local.get("external_dirs")), str(source / "skills")]
        for value in hermes_list(rules.get("external_dirs")):
            dirs.append(str(source / Path(os.path.expandvars(value)).expanduser()))
        skill_config = dict(local, external_dirs=list(dict.fromkeys(dirs)))
        if rules.get("disabled"):
            skill_config["disabled"] = list(dict.fromkeys([*hermes_list(local.get("disabled")), *hermes_list(rules["disabled"])]))
        if "platform_disabled" in rules:
            platforms = dict(local.get("platform_disabled") or {})
            for k, values in rules["platform_disabled"].items():
                platforms[k] = list(dict.fromkeys([*hermes_list(platforms.get(k)), *hermes_list(values)]))
            skill_config["platform_disabled"] = platforms
        additions["skills"] = skill_config
    if mcp and host.get("mcp_servers"):
        servers = bot.get("mcp_servers") or {}
        imported = {k:v for k,v in host["mcp_servers"].items() if k not in servers}
        additions["mcp_servers"] = {**imported, **servers}
        if "toolsets" in host and "toolsets" not in bot:
            additions["toolsets"] = host["toolsets"]
        disabled = (host.get("agent") or {}).get("disabled_toolsets")
        if disabled:
            agent = dict(bot.get("agent") or {})
            agent["disabled_toolsets"] = list(dict.fromkeys([*hermes_list(agent.get("disabled_toolsets")), *hermes_list(disabled)]))
            additions["agent"] = agent
        # Resolve the same explicitly referenced variables as the node without
        # making the rest of the node's dotenv available to this Bot.
        refs = set(re.findall(r"\$\{(?:env:)?([A-Za-z_][A-Za-z_0-9]*)\}", json.dumps(imported)))
        if refs and (source / ".env").is_file():
            values = dotenv_values(source / ".env", interpolate=False)
            env = target / ".env"
            existing = dotenv_values(env, interpolate=False) if env.exists() else {}
            lines = []
            for key in sorted(refs - existing.keys()):
                if values.get(key) is not None:
                    value = values[key].replace("\\", "\\\\").replace("'", "\\'")
                    lines.append(f"{key}='{value}'\n")
            if lines:
                with os.fdopen(os.open(env, os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_WRONLY, 0o600), "a") as out:
                    out.write("\n")
                    out.writelines(lines)
    if any(bot.get(k) != v for k, v in additions.items()):
        with tempfile.TemporaryDirectory(dir=target) as tmp:
            dest = Path(tmp) / "config.yaml"
            _write(dest, yaml.safe_dump({**bot, **additions}, allow_unicode=True, sort_keys=False))
            if _read(config, yaml.safe_load) != bot:
                raise ValueError("Bot 配置已变更，请刷新后重试")
            dest.replace(config)


def inherit_missing_hermes(source, target):
    """Backfill a blank profile on launch. Keep native configuration and logins intact."""
    config = target / "config.yaml"
    env = target / ".env"
    if os.path.lexists(config) or os.path.lexists(target / "auth.json"):
        return
    fd = os.open(target, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if os.path.lexists(config) or os.path.lexists(target / "auth.json"):
            return
        with tempfile.TemporaryDirectory(dir=target, prefix=".inherit-") as tmp:
            stage = Path(tmp)
            seed("hermes", source, stage)
            if not (stage / "config.yaml").is_file():
                return
            if (stage / ".env").is_file():
                try:
                    os.link(stage / ".env", env)
                except FileExistsError:
                    # An interrupted publication can leave just the projected .env.
                    # Never overwrite a profile with independently configured secrets.
                    if (env.is_symlink() or not env.is_file() or
                            env.stat().st_size != (stage / ".env").stat().st_size or
                            env.read_bytes() != (stage / ".env").read_bytes()):
                        return
            elif os.path.lexists(env):
                return
            try:
                os.link(stage / "config.yaml", config)
            except FileExistsError:
                pass  # A native setup completed while the defaults were being staged.
    finally:
        os.close(fd)


def seed(agent, source, target):
    if not source.is_absolute():
        raise ValueError("主机 harness 配置目录需要绝对路径")
    try:
        {"claude":_claude, "codex":_codex, "hermes":_hermes, "kimi":_kimi}[agent](source, target)
    except (TypeError, AttributeError, KeyError, ValueError, OSError, yaml.YAMLError):
        # Native settings and parser diagnostics can contain credentials.
        raise ValueError(f"无法继承主机 {agent} 的模型设置，请检查该节点的配置格式与权限") from None
