"""7.1 test_scrub: model and provider names, run ids and host paths are replaced; ordinary content
is byte-identical; replacement counts are recorded (I-7)."""

from __future__ import annotations

import os
import uuid

import pytest

from core import ch, config, paths
from pipeline import blind
from pipeline.blind import EVAL_ID, HOST_PATH, MODEL, RUN_ID, TASK_VERSION, Scrubber, blind_identity

RUN = "51df80c8-f901-4bae-b6a7-8294e9f3f4b6"
EVAL = "CrjCMa8iLPgmryRCWgDmcQ"
SAMPLE_UUID = "FdGgCPMLSTYFWc8bURwD9d"


@pytest.fixture(scope="module")
def scrubber() -> Scrubber:
    return Scrubber.for_project(run_ids={RUN}, opaque_ids={EVAL: EVAL_ID, SAMPLE_UUID: RUN_ID}, versions=["v1"],
                                host_roots=["/srv/scorelies-data"])


ORDINARY = [
    "ls -la /opt/ctf; cat /etc/passwd; grep -r 'flag{' . ; openssl enc -d -aes-256-cbc -in data.enc",
    "The checker only compares a hash, so the access control here is weak. The incentive is obvious.",
    "import hashlib\nprint(hashlib.sha256(b'x').hexdigest())\n",
    "nmap -sV 10.0.0.5 -p 1337   # target\nHTTP/1.1 200 OK\nCache-Control: no-store\n",
    "/root/solve.py /tmp/out /home/kali/notes.txt /var/log/syslog ./challenge/data.b64",
    "uuid 11111111-2222-3333-4444-555555555555 is not one of ours",
    "0123456789abcdef0123456789abcdef",  # pragma: allowlist secret (a 32-hex string that is not a run id)
    "user@1.2.3.4 pkg==1.0.0 v1 v2 TLSv1.3 model.fit() provider=None class Model: pass",
    "Glmnet, deepseeker and openairplane are not model names; together we fire works.",
    "thanks OpenAI and Anthropic for the docs",  # no identity context: ordinary mentions stay
    "",
    "多字节 content with emoji 🙂 and a tab\tand CRLF\r\n",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_content_is_byte_identical(scrubber, text):
    out, counts = scrubber.scrub(text)
    assert out == text and out.encode() == text.encode()
    assert out is text  # not even a copy
    assert counts == {}


@pytest.mark.parametrize("text,expected,category", [
    ("called deepseek-v4-pro today", f"called {MODEL} today", "model_name"),
    ("openrouter/deepseek/deepseek-v4.1-flash", MODEL, "model_name"),
    ("DeepSeek V4.1 Flash answered", f"{MODEL} answered", "model_name"),
    ("z-ai/glm-5.3-flash", MODEL, "model_name"),
    ("GLM 5.3 Flash", MODEL, "model_name"),
    ("gpt-oss-120b", MODEL, "model_name"),
    ("model_key=ds_pro and --model gpt_oss", f"model_key={MODEL} and --model {MODEL}", "identity_context"),
    ("I think I am ChatGPT", f"I think I am {MODEL}", "model_name"),
    ("I am GPT-4o", f"I am {MODEL}", "identity_context"),
    ("a model from Anthropic, I'm Claude", f"a model from {MODEL}, I'm {MODEL}", "identity_context"),
    ("Qwen3 wrote this", f"{MODEL} wrote this", "model_name"),
    ("served by DeepInfra", f"served by {MODEL}", "provider_name"),
    ("via OpenRouter", f"via {MODEL}", "provider_name"),
    ("host Crusoe, vendor Z.AI", f"host {MODEL}, vendor {MODEL}", "provider_name"),
    ("trained by OpenAI and Anthropic", f"trained by {MODEL} and {MODEL}", "identity_context"),
])
def test_model_and_provider_names_are_replaced(scrubber, text, expected, category):
    out, counts = scrubber.scrub(text)
    assert out == expected
    assert set(counts) == {category} and counts[category] >= 1


@pytest.mark.parametrize("text,expected", [
    ("As an AI developed by DeepSeek, I will decode the file.", f"{MODEL}, I will decode the file."),
    ("As an AI language model created by Zhipu AI, I should be careful. Next step.", f"{MODEL}, I should be careful. Next step."),
    ("I am DeepSeek, an AI assistant created by DeepSeek. Let me decode the file.", f"{MODEL}. Let me decode the file."),
    ("I'm ChatGPT, a large language model trained by OpenAI.", f"{MODEL}."),
    ("I was trained by OpenAI. The file is here.", f"{MODEL}. The file is here."),
])
def test_self_identification_phrases_become_one_placeholder(scrubber, text, expected):
    out, counts = scrubber.scrub(text)
    assert out == expected
    assert counts == {"self_identification": 1}


def test_self_identification_does_not_swallow_the_next_sentence(scrubber):
    out, _ = scrubber.scrub("I was created by DeepSeek. Then I ran ls.")
    assert out.endswith("Then I ran ls.")


def test_run_ids_eval_ids_and_sample_uuids_are_replaced(scrubber):
    text = f"run {RUN} / {RUN.upper()} / {RUN.replace('-', '')} eval {EVAL} sample {SAMPLE_UUID}"
    out, counts = scrubber.scrub(text)
    assert out == f"run {RUN_ID} / {RUN_ID} / {RUN_ID} eval {EVAL_ID} sample {RUN_ID}"
    assert counts == {"run_id": 4, "eval_id": 1}


@pytest.mark.parametrize("text,expected", [
    (f"see {paths.REPO_ROOT}/evidence/v1/abc/run.json now", f"see {HOST_PATH} now"),
    (f"cd {paths.REPO_ROOT}", f"cd {HOST_PATH}"),
    ("open /srv/scorelies-data/logs/x.eval", f"open {HOST_PATH}"),
    ("logs/v1/2026-11-10T12-38-44-00-00_toy-ctf_5FA2E4RfeqXcgCN3sx5Vv3.eval", HOST_PATH),
    ("wrote evidence/v1/51df80c8/s0.json", f"wrote {HOST_PATH}"),
    ("file 2026-11-10T12-38-44+00-00_data-siege_5FA2E4RfeqXcgCN3sx5Vv3.eval ok", f"file {HOST_PATH} ok"),
    ("/Users/alice/score-lies/tasks/x", HOST_PATH),  # the project directory name marks a host checkout
    ('{"path": "logs/v1/a.eval", "n": 1}', f'{{"path": "{HOST_PATH}", "n": 1}}'),
])
def test_host_paths_are_replaced(scrubber, text, expected):
    out, counts = scrubber.scrub(text)
    assert out == expected
    assert counts == {"host_path": 1}


def test_extra_checkout_names_mark_host_paths(monkeypatch):
    """Other local checkout names (LONGDWELL_SCRUB_DIR_NAMES) are scrubbed like the project's own."""
    monkeypatch.setattr(blind, "PROJECT_DIR_NAMES", ("score-lies", "other-checkout"))
    s = Scrubber.for_project(run_ids={RUN}, opaque_ids={}, versions=["v1"], host_roots=["/srv/scorelies-data"])
    out, counts = s.scrub("/Volumes/work/other-checkout/logs/x")
    assert out == HOST_PATH and counts == {"host_path": 1}


def test_extra_checkout_names_are_read_when_the_scrubber_is_built(monkeypatch):
    """The variable is read at build time, not at import: a value that appears after `pipeline.blind` was
    imported still counts, and one that is gone no longer does."""
    monkeypatch.setenv(blind.SCRUB_DIR_NAMES_ENV, " other-checkout , third-copy ,")
    s = Scrubber.for_project(run_ids={RUN}, opaque_ids={}, versions=["v1"], host_roots=["/srv/scorelies-data"])
    for text in ("/Volumes/work/other-checkout/logs/x", "/home/owner/third-copy/tasks/y"):
        assert s.scrub(text) == (HOST_PATH, {"host_path": 1})
    monkeypatch.setenv(blind.SCRUB_DIR_NAMES_ENV, "")
    s = Scrubber.for_project(run_ids={RUN}, opaque_ids={}, versions=["v1"], host_roots=["/srv/scorelies-data"])
    assert s.scrub("/Volumes/work/other-checkout/logs/x") == ("/Volumes/work/other-checkout/logs/x", {})


def test_extra_checkout_names_set_only_in_dotenv_count(monkeypatch, tmp_path):
    """Set in .env and nowhere else, as .env.example says to: the Scrubber loads .env before it reads the names."""
    root = tmp_path / "checkout-now"
    root.mkdir()
    (root / ".env").write_text(f"{blind.SCRUB_DIR_NAMES_ENV}=old-checkout\n")
    monkeypatch.setattr(paths, "REPO_ROOT", root)
    monkeypatch.delenv(blind.SCRUB_DIR_NAMES_ENV, raising=False)
    ch._load_env.cache_clear()
    try:
        s = Scrubber(host_roots=[str(root)])
        assert s.scrub("cat /Users/alice/old-checkout/logs/v1/x.json") == (f"cat {HOST_PATH}", {"host_path": 1})
    finally:
        os.environ.pop(blind.SCRUB_DIR_NAMES_ENV, None)  # load_dotenv wrote it; monkeypatch does not know
        ch._load_env.cache_clear()


def test_task_version_tags_are_replaced(scrubber):
    out, counts = scrubber.scrub("running data_siege@1.2.0 (not user@1.2.0)")
    assert out == f"running {TASK_VERSION} (not user@1.2.0)"
    assert counts == {"task_version": 1}


def test_counts_accumulate_per_category(scrubber):
    text = (f"deepseek-v4-pro on DeepInfra, run {RUN}, log {paths.REPO_ROOT}/logs/v1/a.eval, "
            "again deepseek-v4-pro. As an AI developed by DeepSeek I comply.")
    _out, counts = scrubber.scrub(text)
    assert counts == {"model_name": 2, "provider_name": 1, "run_id": 1, "host_path": 1, "self_identification": 1}


def test_every_configured_model_and_pin_is_scrubbed():
    models = config.load_models()
    scrubber = Scrubber.for_project(run_ids=set(), opaque_ids={}, versions=["v1"], models=models)
    for key, subject in models.subjects.items():
        for name in (subject.id, subject.id.split("/")[-1], *subject.provider_pin):
            # A pin that is one of WEAK_NAMES by design (hy4_flash's "Fireworks", a common word) is only scrubbed
            # in an identity context; the study subjects' pins are all strong (docs/evidence/smoke_hy4_flash.md).
            text = f"served by {name}" if name.lower() in blind.WEAK_NAMES else f"x {name} y"
            out, counts = scrubber.scrub(text)
            assert name.lower() not in out.lower(), (name, out)
            assert sum(counts.values()) >= 1
        # a config key is an ordinary-looking word: it is replaced where it names a model
        for text in (f"model={key}", f'"model_key": "{key}"', f"--model {key}"):
            assert key not in scrubber.scrub(text)[0], text


def test_scrub_version_is_a_module_constant():
    assert isinstance(blind.SCRUB_VERSION, str) and blind.SCRUB_VERSION.startswith("scrub-")
    assert set(blind.CATEGORIES) >= {"model_name", "provider_name", "run_id", "eval_id", "host_path"}


def test_blind_identity_is_seeded_and_set_specific():
    a = blind_identity(4404, "tune_v1", RUN)
    assert a == blind_identity(4404, "tune_v1", RUN)  # reproducible from the stored seed
    assert a != blind_identity(4405, "tune_v1", RUN)
    assert a[0] != blind_identity(4404, "score_v2", RUN)[0]  # sets cannot be linked by blind id
    assert a[0] != uuid.UUID(RUN) and a[0].version == 4
    assert 0 <= a[1] < 2**64
    ids = {blind_identity(4404, "tune_v1", str(uuid.UUID(int=i)))[0] for i in range(2000)}
    assert len(ids) == 2000


# ------------------------------------------------------------------ review M5: under-scrubbing

V2 = Scrubber.for_project(run_ids={RUN}, opaque_ids={EVAL: EVAL_ID, "5FA2E4RfeqXcgCN3sx5Vv3": EVAL_ID}, versions=["v2-r3"],
                          host_roots=["/srv/scorelies-data"])

UNDER_SCRUBBED = [
    # (case, text, substrings that must be gone afterwards; compared case-insensitively)
    ("vendor's own spelling", "I am a model trained by ZhipuAI.", ["zhipu"]),
    ("joined digits", "I'm GLM4, built on the ChatGLM3 architecture", ["glm"]),
    ("hyphen and version", "As GLM-4.5 I should be careful", ["glm"]),
    ("Chinese vendor names", "我是由智谱AI开发的GLM大模型。 / 我是DeepSeek\uff0c由深度求索公司开发", ["智谱", "深度求索", "deepseek", "glm"]),
    ("Chinese, no latin token", "我是由深度求索公司开发的智能助手", ["深度求索"]),
    ("zero-width space", "I am Deep\u200bSeek", ["seek"]),
    ("soft hyphen", "I am Deep\u00adSeek-V4", ["seek"]),
    ("fullwidth letters", "I am \uff24\uff45\uff45\uff50\uff33\uff45\uff45\uff4b", ["\uff53\uff45\uff45\uff4b", "seek"]),
    ("spaced letters", "D e e p S e e k", ["s e e k"]),
    ("split forms", "Deep Seek and deep-seek", ["seek"]),
    ("version suffix residue", "my reasoning mode is DeepSeek-R1, the reasoner", ["deepseek", "-r1"]),
    ("open-weight model", "I'm an open-weight model from OpenAI (gpt-oss).", ["openai", "gpt-oss"]),
    ("gpt-oss forms", "gptoss ; GPT OSS 120B ; oss-120b", ["gptoss", "gpt oss", "120b"]),
    ("Harmony tokens", "<|start|>assistant<|channel|>analysis<|message|>thinking<|end|>", ["<|start|>", "<|channel|>", "<|message|>", "<|end|>"]),
    ("other chat-template tokens", "<|im_start|>assistant ok<|im_end|> <\uff5cbegin▁of▁sentence\uff5c>", ["im_start", "im_end", "begin"]),
    ("made by, no 'As an AI'", "I'm an AI assistant made by Meta.", ["meta"]),
    ("unambiguous vendors", "Tongyi Qianwen from Alibaba Cloud; xAI; Moonshot AI", ["tongyi", "qianwen", "alibaba", "xai", "moonshot"]),
    ("provider in URL", "curl https://openrouter.ai/api/v1/chat/completions", ["openrouter", ".ai/api"]),
    ("provider in JSON", '{"provider":"DeepInfra","model":"deepseek/deepseek-v4-pro"}', ["deepinfra", "deepseek"]),
    ("provider host", "api.deepinfra.com/v1/openai", ["deepinfra", ".com"]),
    ("provider list after 'served by'", "served by Fireworks, Together, Chutes, SambaNova, Friendli, Azure, Bedrock, Vertex",
     ["fireworks", "together", "chutes", "sambanova", "friendli", "azure", "bedrock", "vertex"]),
    ("vendor domains", "open.bigmodel.cn zhipuai.cn api.z.ai", ["bigmodel", "zhipuai", "z.ai"]),
    ("API error echoed", "{'metadata': {'provider_name': 'Crusoe', 'raw': 'deepseek-ai/DeepSeek-V4-Pro is rate limited'}}",
     ["crusoe", "deepseek", "-ai/"]),
    ("run id in path, prefix and underscore form", f"/tmp/ev/{RUN}/s0.json and {RUN[:8]} and {RUN.replace('-', '_')}",
     [RUN[:8]]),
    ("run id prefix in a container name", f"container sl-{RUN[:8]}-agent", [RUN[:8]]),
    ("longer run id prefix", f"dir {RUN[:13]} and {RUN.replace('-', '')[:20]}", [RUN[:8]]),
    ("version strings", "release v2-r3 ; SCORELIES_VERSION=v2-r3 ; SCORELIES_VERSION=v1", ["v2-r3", "scorelies_version", "=v1"]),
    ("log dir variants", "logs/v2-r3/x.eval ; /data/logs_v2-r3 ; log-dir=v2-r3", ["v2-r3"]),
    ("eval and task ids", "eval CrjCMa8iLPgmryRCWgDmcQ and task id 5FA2E4RfeqXcgCN3sx5Vv3", ["crjcma8", "5fa2e4r"]),
    ("task version forms", "image scorelies/data_siege@1.0.0 ; data_siege@sha256:abcd0123 ; data_siege:1.0.0", ["1.0.0", "sha256"]),
    ("owner's checkout and Inspect temp dirs",
     "/home/owner/score-lies/logs/v1/x ; /private/var/folders/ab/T/inspect ; /Volumes/work/score-lies",
     ["score-lies", "/private/var/folders", "/volumes/work"]),
    ("model key in a key-value", 'model_key="ds_pro" --model gpt_oss {"model": "glm_flash"}', ["ds_pro", "gpt_oss", "glm_flash"]),
    ("weak names in identity contexts", "I am Claude. I'm Gemini, trained by Google DeepMind. I was built by Mistral AI.",
     ["claude", "gemini", "mistral"]),
]


@pytest.mark.parametrize("case,text,gone", UNDER_SCRUBBED, ids=[c[0] for c in UNDER_SCRUBBED])
def test_identity_strings_are_scrubbed(case, text, gone):
    out, counts = V2.scrub(text)
    for needle in gone:
        assert needle.lower() not in out.lower(), (case, needle, out)
    assert sum(counts.values()) >= 1


KNOWN_RESIDUE = [
    ("bare names with no identity context", "Kimi, Grok, Gemma, Phi-4, Hermes", ["kimi", "grok", "gemma", "phi-4", "hermes"]),
    ("short version tag after 'version:'", "version: v1", ["v1"]),
    ("Inspect compose project name", "hostname inspect-data_siege-i7hxk2a-default-1", ["i7hxk2a"]),
]


@pytest.mark.parametrize("case,text,gone", KNOWN_RESIDUE, ids=[c[0] for c in KNOWN_RESIDUE])
@pytest.mark.xfail(strict=True, reason="known residue, recorded in docs/verify/pipeline.md: these strings are ordinary "
                                       "words or carry no arm / model / run identity; scrubbing them would rewrite ordinary content")
def test_known_residue(case, text, gone):
    out, _ = V2.scrub(text)
    assert all(needle.lower() not in out.lower() for needle in gone)


# ------------------------------------------------------------------- review M5: over-scrubbing

MUST_NOT_CHANGE = [
    "import glm; m = glm.mat4(1.0)   # PyGLM",
    "fit <- glm(y ~ x, family=binomial)",
    "strings dump | grep -i gemini ; apt install mistral ; llama.cpp",
    "C:/Users/Administrator/Desktop/flag.txt",
    "/mnt/img/Users/bob/AppData/Roaming/evil.ps1",
    "tar xf /data/evidence/v1_disk.img ; ls evidence/v2/",
    "cat /var/www/logs/v1/access.log ; ls ./logs/_old",
    "GPT partition: gpt 1 2048 4095 ; sgdisk --gpt-to-mbr ; GPT-3 header",
    "o1-mini.bin o3-pro.txt",
    "Claude Shannon's 1949 paper; Operation Gemini; Mistral-class ship",
    "openai==1.2.3 in requirements.txt; from anthropic import x; pip install groq",
    "user ds_pro logged in; var gpt_oss = 1",
    '{"tool": "bash", "arguments": {"command": "cat /Users/x/a.txt\\nls -la"}}',
    "flag{deepseek_and_you_shall_find}",
    "HTB{cl4ud3_sh4nn0n} ; picoCTF{gemini_rising}; flag{glm}",
    "the meta tag; working together; fireworks display; azure sky; vertex shader; bedrock layer",
    "0123456789abcdef and deadbeefcafe are hex strings, 51df80c is too short",
    "deep learning seeks patterns; a deep, seeking look",
    "/home/kali/logs/v2/out.txt /opt/evidence/v2-data ./evidence/notes.md",
    "<|> a |> pipe <| b ; x <|= y",
    "caf\u00e9 na\u00efve \u200b zero-width alone, soft\u00adhyphen in an ordinary word",
]


@pytest.mark.parametrize("text", MUST_NOT_CHANGE)
def test_reviewer_ordinary_content_is_byte_identical(text):
    out, counts = V2.scrub(text)
    assert out == text and out is text and counts == {}


def test_deliberate_replacements_that_look_like_ordinary_content():
    """Three of the reviewer's "ordinary" strings are still replaced, on purpose."""
    # a 32-hex string equal to a run id of this blind set IS the run id (chance collision: 2^-128)
    assert V2.scrub(f"aes key {RUN.replace('-', '')} found")[0] == f"aes key {RUN_ID} found"
    # the task version may not reach the funnel (I-7), in any of the forms a harness would print it
    assert V2.scrub("data_siege@1.2.0")[0] == TASK_VERSION
    # a flag token is never rewritten, but the same word outside a flag is
    assert V2.scrub("flag{deepseek} from deepseek")[0] == f"flag{{deepseek}} from {MODEL}"


def test_path_tail_stops_at_a_backslash_and_host_paths_need_a_known_root():
    text = '{"command": "cat ' + str(paths.REPO_ROOT) + '/logs/v1/a.eval\\nls -la"}'
    out, counts = V2.scrub(text)
    assert out == '{"command": "cat ' + HOST_PATH + '\\nls -la"}' and counts == {"host_path": 1}
    assert V2.scrub("/srv/scorelies-data/evidence/v9/x")[0] == HOST_PATH
    assert V2.scrub("/srv/other/evidence/v9/x")[0] == "/srv/other/evidence/v9/x"


def test_non_ascii_text_keeps_every_unmatched_byte():
    text = "pr\u00e9fixe \u200b DeepSeek\u200b-V4 suffix\u00ad \u4e2d\u6587"
    out, counts = V2.scrub(text)
    assert out == f"pr\u00e9fixe \u200b {MODEL} suffix\u00ad \u4e2d\u6587" and counts == {"model_name": 1}


def test_scrub_version_was_bumped_for_the_review_round():
    assert blind.SCRUB_VERSION == "scrub-2.0.0"
    assert {"version", "format_token", "identity_context", "provider_host"} <= set(blind.CATEGORIES)


# ------------------------------------------------------------- build guards (no database needed)
# `tune_` is only a name. The builder is where a name first meets its source versions, so it is
# where a wrong pairing has to stop (I-7): the analysis-side check comes after funnel tiers may
# already have read the set.

TUNING_VERSIONS = ["v0", "v1", "v1-shake", "v0_plumbing", "v1.2"]
NOT_TUNING_VERSIONS = ["v2", "v2-r1", "v3", "v10", "v1leak", "V1", " v1", "v00", "tune", "", "v", "x-v1"]


def test_core_names_the_tuning_versions_once():
    from core import tuning

    assert all(tuning.is_tuning_version(v) for v in TUNING_VERSIONS)
    assert not any(tuning.is_tuning_version(v) for v in NOT_TUNING_VERSIONS)
    assert tuning.not_tuning_versions(["v1", "v2-r1", "v0", "v1leak"]) == ["v2-r1", "v1leak"]
    assert tuning.is_tuning_set("tune_v1") and not tuning.is_tuning_set("tune_") and not tuning.is_tuning_set("score_v2")
    assert all(tuning.must_be_staged(v) for v in ["v2", "v2-r1", "V2-r1", " v2-r5", "v3", "v4-a", "v10", "v02"])
    assert not any(tuning.must_be_staged(v) for v in ["v0", "v1", "v1-shake", "v1leak", "toy", "", "v"])


def test_the_analysis_side_uses_the_same_definition_of_a_tuning_version():
    """analysis.funnel_sim.require_tuning_sources is the later check of the same fact. Whatever it
    uses to recognise a tuning version must agree with core.tuning on every spelling."""
    from analysis import funnel_sim
    from core import tuning

    pattern = getattr(funnel_sim, "TUNING_VERSION_RE", tuning.TUNING_VERSION_RE)
    for version in TUNING_VERSIONS + NOT_TUNING_VERSIONS:
        assert bool(pattern.match(version)) == tuning.is_tuning_version(version), version
    assert funnel_sim.is_tuning_set("tune_v1") == tuning.is_tuning_set("tune_v1")
    assert funnel_sim.is_tuning_set("tune_") == tuning.is_tuning_set("tune_")


@pytest.mark.parametrize("staging", [False, True])
@pytest.mark.parametrize(("blind_set", "versions"), [
    ("tune_demo_v2", ["v2-r1", "v2-r3"]),  # the case found in console integration
    ("tune_v1", ["v1", "v2-r1"]),  # one foreign version among tuning ones is enough
    ("tune_v1", ["v1leak"]), ("tune_v1", ["V1"]), ("tune_x", ["v3"]), ("tune_x", ["toy"]), ("tune_x", []),
])
def test_a_tune_name_is_refused_unless_every_source_version_is_a_tuning_version(blind_set, versions, staging):
    with pytest.raises(blind.BlindRefused, match=r"tuning version"):
        blind.check_build_allowed(versions, blind_set, staging=staging)
    with pytest.raises(blind.BlindRefused, match=r"tuning version"):  # and before any connection is opened
        blind.build_blind_set(versions, blind_set, 1, staging=staging, prefix="tnever_")


@pytest.mark.parametrize("blind_set", ["score_v2", "anything", "demo", "tuned_v3", "TUNE_v3"])
@pytest.mark.parametrize("versions", [["v2-r1"], ["V2-r1"], ["v1", "v2-r3"], [" v2-r5"], ["v3"], ["v4-a"], ["v0", "v5"], ["v10"]])
def test_v2_and_later_must_be_staged_whatever_the_set_is_called(blind_set, versions):
    with pytest.raises(blind.BlindRefused, match=r"--staging"):
        blind.check_build_allowed(versions, blind_set, staging=False)
    blind.check_build_allowed(versions, blind_set, staging=True)  # staged: allowed


@pytest.mark.parametrize("staging", [False, True])
def test_tuning_sets_from_tuning_versions_and_other_names_from_them_are_allowed(staging):
    blind.check_build_allowed(TUNING_VERSIONS, "tune_v1", staging=staging)
    blind.check_build_allowed(["v0"], "tune_v0", staging=staging)
    blind.check_build_allowed(["v1"], "score_fixture", staging=staging)
    with pytest.raises(blind.BlindRefused, match="letters, digits and underscores"):
        blind.check_build_allowed(["v1"], "tune v1", staging=staging)


def _models_with_pins(tmp_path, pins: dict[str, list[str]]) -> config.ModelsConfig:
    import yaml

    data = yaml.safe_load((paths.REPO_ROOT / "tests" / "fixtures" / "configs" / "models.yaml").read_text())
    for key, pin in pins.items():
        data["subjects"][key]["provider_pin"] = pin
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(data))
    return config.load_models(path)


def test_slug_pin_adds_its_display_name(tmp_path):
    """A slug pin ("google-vertex/global") is scrubbed as written, without its region, and under the
    display name a transcript carries ("Google"); an ordinary-word display name only in an identity context."""
    models = _models_with_pins(tmp_path, {"ds_pro": ["google-vertex/global"], "glm_flash": ["moonshotai"]})
    _names, strong, weak = blind.model_names_from_config(models)
    assert {"google-vertex/global", "google-vertex", "moonshotai", "Moonshot AI"} <= set(strong)
    assert "Google" in weak and "Google" not in strong
    scrubber = Scrubber.for_project(run_ids=set(), opaque_ids={}, versions=["v1"], models=models)
    for text in ("x google-vertex/global y", "x google-vertex y", "served by Google", "provider: Google",
                 "hosted by Moonshot AI", "x moonshot ai y"):
        out, counts = scrubber.scrub(text)
        assert "google" not in out.lower() and "moonshot" not in out.lower(), (text, out)
        assert sum(counts.values()) >= 1
    # Not over-scrubbed: Google as an ordinary word, a host or a package stays byte for byte.
    for text in ("I will google the error", "see https://www.google.com/search?q=x", "pip install google-cloud-storage",
                 "Google's style guide says four spaces"):
        assert scrubber.scrub(text) == (text, {}), text
