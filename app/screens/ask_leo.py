import streamlit as st

from app import ui
from leo import client, leo

ui.page("Ask Leo")
ai = client.status()
if not ai["ready"]:
    st.info(f"{ai['hint']} Everything else still works.")
chat = st.session_state.setdefault("chat", [])
if not chat:
    st.write("Leo answers from your saved prices, filings and news, and shows the evidence.")
    for example in ("Why did Reliance move?", "How do my returns compare with the Nifty?",
                    "How is the Indian market?", "Why is my portfolio down today?"):
        if st.button(example):
            st.session_state["ask"] = example
            st.rerun()
for answer in chat:
    st.chat_message("user").markdown(ui.text(answer["question"]))
    with st.chat_message("assistant"):
        ui.show_answer(answer)
typed = st.chat_input("Ask about a stock, a market or your portfolio", max_chars=500)
if question := typed or st.session_state.pop("ask", None):
    st.chat_message("user").markdown(ui.text(question))
    with st.chat_message("assistant"):
        with st.spinner("Leo is reading the evidence…"):
            answer = leo.ask(question)
        ui.show_answer(answer)
    chat.append(answer)
if chat and st.button("Clear"):
    chat.clear()
    st.rerun()
