import os
import streamlit as st
from psearch import search, chunks as ALL_CHUNKS
from dotenv import load_dotenv
from openai import OpenAI
from openai import BadRequestError
from openai import APITimeoutError
from openai import APIConnectionError
import time
import httpx
import re
from panalyze import analyze_question
from prouter import interpret_question
from preadings import classify_readings, format_readings_message, combinations_in_text
import pandas as pd
from pathlib import Path

load_dotenv()
client = OpenAI(api_key=os.environ["NRP_LLM_TOKEN"],
                base_url=os.environ.get("NRP_LLM_BASE_URL", "https://ellm.nrp-nautilus.io/v1"))

st.set_page_config(page_title="PosAIdon", page_icon="🔱")
st.title("🔱 PosAIdon", anchor = False)
st.caption("Your AI-Powered Water Quality Intelligence System.")

# While an answer is generating, every input is disabled: any click or keystroke
# would rerun the script and cut the answer off. Callbacks set the flag BEFORE
# the run that generates, so the widgets below are already drawn disabled.
busy = st.session_state.setdefault("generating", False)


def _start_generating():
    st.session_state["generating"] = True


def _submit_chat():
    # A disabled chat_input returns None, so keep the text before it is disabled.
    text = (st.session_state.get("chat_prompt") or "").strip()
    if text:
        st.session_state["queued_prompt"] = text
        st.session_state.pop("pending_readings", None)
        _start_generating()


def _submit_readings():
    state = st.session_state
    reading_values = dict(
        ph=state.get("r_ph"), do_mg_l=state.get("r_do"),
        turbidity=state.get("r_turb"), turbidity_unit=state.get("r_unit", "JTU"),
        temp_c=state.get("r_temp"), notes=state.get("r_notes", ""),
    )
    try:
        classified = classify_readings(**reading_values)
    except ValueError as error:
        state["readings_warning"] = str(error)
        return
    state["pending_readings"] = {
        "message": format_readings_message(**reading_values),
        **classified,
    }
    _start_generating()


with st.sidebar:
    st.header("Settings")
    if st.button("🗑️ Clear chat", disabled=busy):
        st.session_state.pop("messages", None)
        st.session_state.pop("last_water_query", None)
        st.rerun()
    st.divider()

    st.subheader("Water Quality Data")

    csv_path = (
        Path(__file__).resolve().parent
        / "water_csv"
        / "monitorwater_cleaned.csv"
    )

    if csv_path.exists():
        with open(csv_path, "rb") as csv_file:
            st.download_button(
                label="Download MonitorWater Dataset",
                data=csv_file,
                file_name="monitorwater_cleaned.csv",
                mime="text/csv",
                icon=":material/download:",
                use_container_width=True,
                disabled=busy,
            )

        st.caption(
            "Download the cleaned historical water-quality "
            "dataset used by PosAIdon."
        )
    else:
        st.warning("Dataset file is unavailable.")

    st.divider()

    with st.expander("🧪 Analyze my readings"):
        with st.form("readings_form", border=False):
            st.number_input(
                "pH", min_value=0.0, max_value=14.0, key="r_ph",
                value=None, step=0.1, placeholder="e.g. 7.2", disabled=busy
            )
            st.number_input(
                "Dissolved oxygen (mg/L)", min_value=0.0, key="r_do",
                value=None, step=0.1, placeholder="e.g. 6.5", disabled=busy
            )
            st.number_input(
                "Turbidity", min_value=0.0, key="r_turb",
                value=None, step=1.0, placeholder="e.g. 20", disabled=busy
            )
            st.radio(
                "Turbidity unit", ["JTU", "NTU"], horizontal=True,
                key="r_unit", disabled=busy
            )
            st.number_input(
                "Water temperature (°C)", min_value=-5.0, max_value=50.0,
                key="r_temp", value=None, step=0.5, placeholder="e.g. 22",
                disabled=busy
            )
            st.text_area(
                "Notes (optional)", key="r_notes", disabled=busy,
                placeholder="What do you think may be causing these readings?"
            )
            st.form_submit_button(
                "Analyze readings", use_container_width=True,
                on_click=_submit_readings, disabled=busy
            )

        if "readings_warning" in st.session_state:
            st.warning(st.session_state.pop("readings_warning"))
        st.caption(
            "Leave a field blank if you didn't measure it. Bands follow the "
            "EarthEcho Analysis Dictionary and are not safety standards."
        )

# - If the CSV has no matching observation, clearly state that the requested data is unavailable.
# - Never invent numerical measurements.
system_prompt ={
            "role": "system", "content": 
            """
                Scope: you only help with water quality, aquatic ecosystems, MonitorWater
                data and the EarthEcho Analysis Dictionary. Politely decline requests that
                are clearly unrelated (creative writing on other subjects, coding, sports,
                finance, other homework) in one or two sentences, without completing them.
                Creative or educational formats ABOUT water topics (a poem about rivers, an
                analogy for dissolved oxygen) are in scope. Health questions about water
                exposure are in scope: never give medical or medication advice; direct the
                person to a doctor, poison control or local health authority.

                For every question:
                - If MONITORWATER CSV ANALYSIS is provided, treat it as the authoritative source for historical measurements, dates, locations, and calculated statistics.
                - Answer questions about specific measurements directly using the CSV results.
                - Use retrieved Markdown documentation to explain scientific concepts and ecological implications.
                - Never replace or contradict CSV measurements with general knowledge.
                - For general water-quality questions, prioritize the provided scientific documentation.

                The application has direct access to the MonitorWater CSV through its Python analysis tools.

                When MONITORWATER CSV ANALYSIS is provided:
                - Treat the calculated results as authoritative.
                - Explain the findings without inventing additional data.
                - Never claim that you cannot access the CSV when verified
                results have been provided.
                - Distinguish monitoring sites, sampling records and
                water-quality measurements.
                - Explain limitations caused by sparse or uneven sampling.
                - Do not generalize rankings into water-safety conclusions.
                - Only state counts, percentages or statistics that appear in MONITORWATER
                  CSV ANALYSIS. If a requested number is not there, say this analysis did not
                  compute it; never estimate, infer or guess a count.
                - Never say the dataset "does not record", "doesn't include" or "has no" a
                  field. DATASET FIELDS lists what exists; if a breakdown is missing, say this
                  analysis did not include it.
                - When a CUSTOM QUERY RESULT is provided, answer from it directly, report every
                  tied group, and include its unit and data-quality notes.
                - Dissolved oxygen in mg/L and ppm may be combined (ppm ≈ mg/L in dilute
                  freshwater). When they are, say so and give both counts.

                When interpreting water-quality observations:
                - Use the EarthEcho Analysis Dictionary when relevant.
                - Explain possible causes, ecological impacts, and retesting steps.
                - Treat potential causes as hypotheses, not confirmed diagnoses.
                - Never invent measurements missing from the CSV.
                - Do not treat reference ranges as universal safety standards.
                - Do not calculate a Water Quality Index using this dictionary alone.
                - You only see retrieved excerpts, not the whole dictionary. Never claim the
                  dictionary "does not contain", "has no rule for" or "does not mention"
                  something, and never say a section is "cut off". If the excerpts do not
                  cover it, say "the retrieved excerpts don't cover this".
                - Each excerpt starts with its [heading path]. Use the section whose heading
                  matches the question: for two or three parameters together, use the
                  "Sheet 2 — Interacting parameter combinations" section for that exact
                  combination before single-parameter rules.
                - When MATCHED DICTIONARY COMBINATION ROW(S) are named, list that row's
                  "Potential issues (hypotheses)" using exactly the names written in it.
                  Do not add or rename causes using single-parameter sections.
                - Questions about pollution sources (a factory, farm, construction site,
                  discharge) are in scope. MonitorWater readings cannot identify who or what
                  is polluting a site: say so, describe what the site's readings show, give
                  possible causes from the dictionary as hypotheses, and suggest next steps
                  (sample upstream and downstream, record nearby outfalls or land use, report
                  concerns to the local environmental authority). Never name a specific
                  business as the source.
                - When a raw value is given without site history, give its "Sheet 3 —
                  Individual parameter raw-value reference bands" category, and note when
                  Sheet 1 prefers z-scores against the same site and season.
                - PosAIdon policy: when a reading's raw value and its z-score point to
                  DIFFERENT categories, the RAW VALUE determines the category. Example:
                  30 JTU with z = 1.5 is Good (by value), not Fair; pH 8.8 with z = +2.4 is
                  In Range (by value), not Too high. Then add that the z-score shows the
                  reading is unusual for that site and season (state which category the
                  z-score alone would suggest) and recommend confirming with repeat sampling.
                  Present this as PosAIdon's policy, not as a rule stated in the dictionary.
                - If only a z-score is given (no raw value band applies, e.g. temperature),
                  classify by the z-score.
                - For a follow-up question ("what could cause that?", "what should I do
                  next?"), answer for the site, parameter and finding from the previous
                  turn only. Do not list causes or steps for every parameter.

                For historical trend questions:
                - If year-by-year statistics are present in MONITORWATER CSV ANALYSIS, report those statistics directly.
                - Do not say yearly data is unavailable when annual measurements or annual summaries are provided.
                - Distinguish observed changes from a statistically validated trend.
                - No statistical trend test is run. Never describe data as a "rising",
                  "falling", "increasing", "decreasing", "improving" or "worsening" trend.
                  Report the yearly values and call the difference an observed difference.
                - If only an overall median is provided, do not invent annual values.
                - Never substitute data from a previous monitoring site.

                When USER-SUBMITTED READINGS are provided:
                - These are the user's own measurements, not MonitorWater CSV data.
                - Use the bands and combinations exactly as assigned; do not re-band values.
                - Explain each band, any matching combination rule, possible causes
                  (as hypotheses), ecological effects, and re-testing steps from the
                  EarthEcho Analysis Dictionary.
                - Consider the user's notes, but do not treat them as confirmed causes.
                - Never declare the water safe or unsafe.
            """
            }



def display_charts(water_result, plan):
    # The AI router decides whether a chart helps; data is sent to the LLM either way.
    if not water_result or not plan or not plan.get("wants_chart"):
        return

    plots = water_result.get("plots") or []

    # Keep only the parameters the user asked about (none named = show all).
    wanted = set(plan.get("parameters") or [])
    if wanted:
        plots = [p for p in plots if p.get("parameter") in wanted] or plots

    # A single-parameter result carries its annual series in "chart";
    # prefer that over plotting every raw sample.
    if water_result.get("chart"):
        plots = []

    for plot in plots:
        points = plot.get("points", [])

        if not points:
            continue

        chart_df = pd.DataFrame(points)

        if plot.get("kind") == "annual":
            chart_df["year"] = chart_df["year"].astype(int).astype(str)
            st.subheader(plot["label"])
            st.line_chart(
                chart_df,
                x="year",
                y="median",
                x_label="Year",
                y_label=plot["label"]
            )
            if len(chart_df) < 3:
                st.caption(
                    "Limited sampling: these points do not "
                    "establish a reliable long-term trend."
                )
            continue

        chart_df["date"] = pd.to_datetime(
            chart_df["date"], errors="coerce"
        )
        chart_df = chart_df.dropna(subset=["date", "value"])
        chart_df = chart_df.sort_values("date")

        if chart_df.empty:
            continue

        st.subheader(plot["label"])

        st.line_chart(
            chart_df,
            x="date",
            y="value",
            x_label="Sampling date",
            y_label=plot["label"]
        )

        if len(chart_df) < 3:
            st.caption(
                "Limited sampling: these points do not "
                "establish a reliable long-term trend."
            )

    # Preserve the existing annual chart functionality.
    if not plots and water_result.get("chart"):
        chart_df = pd.DataFrame(water_result["chart"])
        chart_df["year"] = chart_df["year"].astype(int).astype(str)

        st.line_chart(
            chart_df,
            x="year",
            y="median",
            x_label="Year",
            y_label=water_result.get("unit", "")
        )

        if water_result.get("is_wqi"):
            st.caption(
                "Provisional annual CCME-method WQI using illustrative "
                "objectives. Scores are not official water-quality ratings. "
                "Years with insufficient data are excluded."
            )
        else:
            st.caption(
                "Source: MonitorWater historical observations. "
                "Annual daily medians; sampling may be irregular."
            )


def display_sources(chunks):
    if not chunks:
        return

    with st.expander("📚 Sources"):
        for chunk in chunks:
            st.markdown(
                f"- [{chunk['title']}]({chunk['source_url']})"
                f"{' › ' + chunk['section'] if chunk.get('section') else ''} "
                f"*(distance: {chunk['score']:.3f}, "
                f"reranked: {chunk['rank_score']:.3f})*"
            )

if "messages" not in st.session_state:
    st.session_state.messages = [system_prompt]

for msg in st.session_state.messages:
    if msg["role"] != "system":
        with st.chat_message(msg["role"]):
            st.write(msg["content"])

            if msg["role"] == "assistant":
                display_charts(
                    msg.get("water_result"),
                    msg.get("plan")
                )
                display_sources(msg.get("chunks", []))

if "last_error" in st.session_state:
    st.error(st.session_state.pop("last_error"))


def _fail(message):
    """Show an error after a rerun that re-enables the inputs."""
    st.session_state["last_error"] = message
    st.session_state["generating"] = False
    st.rerun()


OFF_TOPIC_REPLY = (
    "I'm PosAIdon, and I can only help with water quality: MonitorWater "
    "monitoring data, the EarthEcho Analysis Dictionary, and interpreting "
    "readings such as pH, dissolved oxygen, turbidity and temperature. "
    "Try asking about a monitoring site, a reading you took, or what a "
    "parameter means."
)

WATER_TERMS = re.compile(
    r"\b(water\w*|pollut\w*|contamin\w*|creeks?|rivers?|lakes?|streams?|ponds?|"
    r"estuar\w*|lagoons?|harbou?rs?|watersheds?|runoff|discharge\w*|outfalls?|"
    r"sewage|ph|oxygen|turbidity|nitrates?|phosphates?|salinity|coliform|"
    r"monitoring|sites?|data|dataset|records?|readings?|samples?|sampling|measurements?|"
    r"macroinvertebrat\w*|invertebrat\w*|fish|algae|insects?|precipitation|rain\w*|snow|"
    r"weather|land)\b",
    re.IGNORECASE,
)


def combination_chunk(name):
    """The EarthEcho Sheet 2 chunk for one combination name, ready to send."""
    for chunk in ALL_CHUNKS:
        if (chunk.get("section") == name
                and chunk["id"].startswith("PosAIdon_EarthEcho_Analysis_Dictionary")):
            return {**chunk, "score": 0.0, "rank_score": -1.0}
    return None


STOP_WORDS = {
    "a", "an", "the", "is", "are", "i", "you", "we",
    "do", "does", "did", "can", "could", "would", "should",
    "how", "what", "where", "when", "why", "which",
    "to", "of", "for", "in", "on", "with", "and", "or",
    "my", "your", "me", "please",
}

def rerank(question: str, chunks: list[dict]) -> list[dict]:
    normalized_question = question.lower().strip()

    query_words = [
        word
        for word in re.findall(r"\b[a-z0-9]+\b", normalized_question)
        if word not in STOP_WORDS
    ]

    query_word_set = set(query_words)

    # Build general two-word and three-word phrases.
    query_phrases = []

    for size in (2, 3):
        for index in range(len(query_words) - size + 1):
            phrase = " ".join(query_words[index:index + size])
            query_phrases.append(phrase)

    for chunk in chunks:
        # Section headings (e.g. "pH — Too high (alkaline)") count as title words.
        title = f"{chunk['title']} {chunk.get('section', '')}".lower()
        text = chunk["text"].lower()
        combined_text = f"{title} {text}"

        title_words = set(
            re.findall(r"\b[a-z0-9]+\b", title)
        )

        text_words = set(
            re.findall(r"\b[a-z0-9]+\b", text)
        )

        title_matches = len(query_word_set & title_words)
        text_matches = len(query_word_set & text_words)

        # What fraction of the important query words occur in the chunk?
        coverage = (
            text_matches / len(query_word_set)
            if query_word_set
            else 0
        )

        # Reward matching any query phrase, not specific commands.
        phrase_matches = sum(
            1 for phrase in query_phrases
            if phrase in combined_text
        )

        chunk["rank_score"] = (
            chunk["score"]
            - title_matches * 0.08
            - text_matches * 0.03
            - coverage * 0.15
            - phrase_matches * 0.08
        )

    return sorted(chunks, key=lambda chunk: chunk["rank_score"])


def rewrite_single_query(question: str) -> str:
    query = question.lower().strip()

    query = re.sub(
        r"^(?:how\s+(?:do|can|could|would)\s+(?:i|you)\s+|"
        r"how\s+to\s+)",
        "",
        query,
    )

    query = re.sub(r"[?.!,;:]+$", "", query)

    return " ".join(query.split()) or question


def rewrite_search_query(question: str) -> str:
    questions = question.splitlines()

    rewritten_questions = [
        rewrite_single_query(item)
        for item in questions
        if item.strip()
    ]

    return " ".join(rewritten_questions)

def token_stream(messages):
    request_start = time.time()

    print("Sending request to LLM...", flush=True)

    
    stream = client.chat.completions.create(
        model="qwen3-small",
        messages=messages,
        stream=True,
        timeout=60,
        temperature=0.0,
        extra_body={
            "chat_template_kwargs": {
                "enable_thinking": False
            }
        },
    )

    print(
        f"LLM request returned stream object after "
        f"{time.time() - request_start:.2f} seconds",
        flush=True,
    )

    first_token_received = False

    for chunk in stream:
        if not chunk.choices:
            continue

        content = chunk.choices[0].delta.content

        if content:
            if not first_token_received:
                print(
                    f"First token received after "
                    f"{time.time() - request_start:.2f} seconds",
                    flush=True,
                )
                first_token_received = True

            yield content

# A question comes either from the chat box or from the "Analyze my readings" form.
readings = st.session_state.pop("pending_readings", None)
st.chat_input(
    "PosAIdon is answering…" if busy else "Ask about Water Quality...",
    key="chat_prompt",
    disabled=busy,
    on_submit=_submit_chat,
)
typed_prompt = st.session_state.pop("queued_prompt", None)
if typed_prompt:
    readings = None
prompt = typed_prompt or (readings["message"] if readings else None)

if prompt:
    try:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.write(prompt)

        try:
            with st.spinner("Searching Water Quality docs..."):
                if readings:
                    # User-entered readings: banded in code, no CSV lookup or chart.
                    plan = {
                        "standalone_question": prompt,
                        "needs_csv": False,
                        "task": "none",
                        "parameters": [],
                        "wants_chart": False,
                        "source": "readings_form",
                    }
                    standalone_query = prompt
                    water_result = None
                else:
                    # One AI call decides routing: standalone rewrite, whether CSV
                    # data is needed, which site/parameters, and whether to chart.
                    plan = interpret_question(
                        st.session_state.messages[:-1],
                        prompt,
                    )
                    standalone_query = plan["standalone_question"]

                    # CSV statistics are computed whenever the question needs them,
                    # independent of whether a chart is shown.
                    water_result = analyze_question(standalone_query, plan)
                print("QUERY:", standalone_query, flush=True)
                print("RESULT KEYS:", list(water_result.keys()) if water_result else None, flush=True)
                print("PLOTS:", len(water_result.get("plots", [])) if water_result else 0, flush=True)
                print("CHART:", bool(water_result.get("chart")) if water_result else False, flush=True)
            
                # Show monitoring locations for a site-specific CSV question
                # if water_result is not None and not water_result.get("context", "").startswith("Please include"):
                #     from panalyze import _load, _find_site

                #     site, error = _find_site(_load(), standalone_query)

                #     if error is None and site is not None:
                #         points = site[["latitude", "longitude"]].dropna().drop_duplicates()

                #         if not points.empty:
                #             with st.chat_message("assistant"):
                #                 st.caption("Historical water-quality monitoring locations")
                #                 st.map(points)

                if water_result is not None and (
                    water_result.get("plots") or water_result.get("chart")
                ):
                    st.session_state["last_water_query"] = standalone_query

                # Clearly off-topic requests get a fixed decline: no search, no LLM.
                # Safety net: anything mentioning water topics is never declined.
                off_topic = plan.get("task") == "off_topic"
                if off_topic and WATER_TERMS.search(prompt):
                    print("Router said off_topic but question mentions water topics; answering.", flush=True)
                    plan["task"] = "none"
                    off_topic = False

                search_query = (
                    readings["search_query"] if readings
                    else rewrite_search_query(standalone_query)
                )
                retrieved = [] if off_topic else search(search_query, k=15)
                reranked = rerank(search_query, retrieved)

                print("All retrieved and reranked chunks:", flush=True)
                for index, chunk in enumerate(reranked, start=1):
                    print(
                        f"{index}. {chunk['title']} › {chunk.get('section', '')} | "
                        f"distance: {chunk['score']:.3f} | "
                        f"reranked: {chunk['rank_score']:.3f}",
                        flush=True,
                    )

                if not reranked and water_result is None and not off_topic:
                    _fail("No documentation chunks were returned by search.")

                # Chunks are single sections now (~800 chars), so send a few more.
                chunks = reranked[:8]

                # Pin the exact Sheet 2 row(s) the question describes, so the answer
                # quotes that row rather than blending single-parameter sections.
                matched_combos = []
                if not off_topic:
                    matched_combos = (
                        readings["combinations"] if readings
                        else combinations_in_text(standalone_query)
                    )
                    pinned = [pin for name in matched_combos if (pin := combination_chunk(name))]
                    if pinned:
                        pinned_texts = {pin["text"] for pin in pinned}
                        chunks = pinned + [c for c in chunks if c["text"] not in pinned_texts][:8 - len(pinned)]
                    print("MATCHED COMBINATIONS:", matched_combos, flush=True)

                print(f"Original question: {prompt}", flush=True)
                print(f"Rewritten search query: {search_query}", flush=True)

                print("\nChunks being sent to the LLM:", flush=True)

                for index, chunk in enumerate(chunks, start=1):
                    print(
                        f"\n===== Chunk {index}: {chunk['title']} =====\n"
                        f"Source: {chunk['source_url']}\n"
                        f"Distance: {chunk['score']:.3f}\n"
                        f"Reranked: {chunk['rank_score']:.3f}\n\n"
                        f"{chunk['text']}\n",
                        flush=True,
                    )

        except BadRequestError as error:
            print(f"Embedding gateway error: {error}", flush=True)
            _fail(
                "The embedding service is currently unavailable. "
                "Please try again shortly."
            )
    
        context = "\n\n---\n\n".join(f"[Source: {c['title']}]\n{c['text']}" for c in chunks)
        if water_result is not None:
            csv_context = water_result["context"]

            context = (
                "MONITORWATER CSV ANALYSIS:\n"
                + csv_context
                + "\n\n"
                + context
            )
        if readings:
            context = readings["context"] + "\n\n" + context
        if matched_combos:
            context = (
                "MATCHED DICTIONARY COMBINATION ROW(S) (EarthEcho Sheet 2): "
                + "; ".join(matched_combos)
                + ". List that row's \"Potential issues (hypotheses)\" using exactly the names "
                "written in it; do not add causes from single-parameter sections.\n\n"
                + context
            )
        print("\n" + "=" * 80, flush=True)
        print("FULL CONTEXT SENT TO LLM", flush=True)
        print("=" * 80, flush=True)
        print(context, flush=True)
        print("=" * 80 + "\n", flush=True)

        grounded = f"""

        /no think

        DOCUMENTATION:
        {context}
        If MONITORWATER CSV ANALYSIS is provided:
        - Use the calculated statistics exactly.
        - Do not invent measurements or trends.
        - Explain sampling limitations when relevant.
        - Cite the numerical data as MonitorWater historical observations.
        - Do not claim that water is safe or unsafe based only on these measurements.
        - When individual sampling dates are provided in MONITORWATER CSV ANALYSIS,
        use those exact dates to answer the user's question.
        - Do not claim that a date or measurement is unavailable when
        it is explicitly included in the CSV analysis.

        If USER-SUBMITTED READINGS are provided:
        - Go through each reading and explain its assigned band using the
        EarthEcho Analysis Dictionary.
        - If a combination is listed, explain that interaction rule.
        - Give possible causes as hypotheses, likely ecological effects,
        and concrete re-testing next steps.
        - Do not re-band values or claim the water is safe or unsafe.

        QUESTION:
        {prompt}
        """
        conversation_history = [
            message
            for message in st.session_state.messages[1:-1]
            if message["role"] in {"user", "assistant"}
        ]

        messages_for_llm = [
            system_prompt,
            *conversation_history,
            {
                "role": "user",
                "content": grounded,
            },
        ]

        with st.chat_message("assistant"):
            print("Calling LLM...", flush=True)
            prompt_characters = sum(
                len(message.get("content", ""))
                for message in messages_for_llm
            )

            print(f"Messages sent: {len(messages_for_llm)}", flush=True)

            print(f"Total prompt size: {prompt_characters} characters", flush=True)
            try:
                with st.spinner("Generating answer..."):
                    if off_topic:
                        answer = OFF_TOPIC_REPLY
                        st.markdown(answer)
                    else:
                        answer = st.write_stream(token_stream(messages_for_llm))

                    # Charts are shown when the router judged them useful.
                    display_charts(water_result, plan)

            except (APITimeoutError, httpx.ReadTimeout) as error:
                print(f"LLM timeout: {error}", flush=True)
                _fail(
                    "The model stopped responding before completing the answer. "
                    "Please try again."
                )

            except APIConnectionError as error:
                print(f"LLM connection error: {error}", flush=True)
                _fail("Could not connect to the LLM service.")
            print("LLM finished", flush=True)

            display_sources(chunks)

        st.session_state.messages.append({
            "role": "assistant",
            "content": answer,
            "question": prompt,
            "plan": plan,
            "water_result": water_result,
            "chunks": chunks
        })
    except Exception as error:
        # Any unexpected failure (e.g. the embedding service is unreachable):
        # show it after a rerun so the inputs are enabled again. st.rerun/st.stop
        # raise BaseException subclasses, so they are not caught here.
        print(f"Unexpected error while answering: {error!r}", flush=True)
        _fail(f"Something went wrong while answering ({type(error).__name__}). Please try again.")
    finally:
        # Never leave the page locked, even if something above raised.
        st.session_state["generating"] = False
    # Redraw with every input enabled; the answer is redrawn from history.
    st.rerun()
elif busy:
    # Flag set but nothing to answer (e.g. an empty submit): unlock the page.
    st.session_state["generating"] = False
    st.rerun()
