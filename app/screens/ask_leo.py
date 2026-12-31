from pathlib import Path

import streamlit as st

from app import ui
from leo import client, leo

ui.page("Ask Leo")
ai = client.status()
if not ai["ready"]:
    st.info(f"{ai['hint']} Everything else still works.")
chat = st.session_state.setdefault("chat", [])
FACES = {"user": ":material/person:", "assistant": str(Path(__file__).parents[1] / "static" / "icon.png")}
EXAMPLES = ("Why did Reliance move?", "How do my returns compare with the Nifty?", "How is the Indian market?",
            "Is there anything I should worry about?", "How risky is my portfolio?",
            "Would buying the dip have worked on TCS?", "Explain the chart of TCS",
            "Any red flags in my stocks?", "How did my last month go?")
typed = st.chat_input("Ask about a stock, a market or your portfolio", max_chars=500)
question = typed or st.session_state.pop("ask", None)
if not chat and not question:
    st.write("Leo answers from your saved prices, filings and news, and shows the evidence.")
    for start in range(0, len(EXAMPLES), 3):
        for column, example in zip(st.columns(3), EXAMPLES[start:start + 3], strict=True):
            if column.button(example, width="stretch"):
                st.session_state["ask"] = example
                st.rerun()
for answer in chat:
    st.chat_message("user", avatar=FACES["user"]).markdown(ui.text(answer["question"]))
    with st.chat_message("assistant", avatar=FACES["assistant"]):
        ui.show_answer(answer)
if question:
    st.chat_message("user", avatar=FACES["user"]).markdown(ui.text(question))
    with st.chat_message("assistant", avatar=FACES["assistant"]):
        with st.spinner("Leo is reading the evidence…"):
            answer = leo.ask(question)
        ui.show_answer(answer)
    chat.append(answer)
if chat and st.button("Start again"):
    chat.clear()
    st.rerun()
