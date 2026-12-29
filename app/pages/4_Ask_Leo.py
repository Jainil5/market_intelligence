import streamlit as st

from app import ui
from leo import client, leo

ui.page("Ask Leo")
ai = client.status()
if not ai["ready"]:
    st.info(f"{ai['hint']} Everything else still works.")
chat = st.session_state.setdefault("chat", [])
if not chat:
    st.write("Try “Why did Reliance move?”, “Why is my portfolio down today?” or “How is the Indian market?”")
for answer in chat:
    st.chat_message("user").markdown(ui.text(answer["question"]))
    with st.chat_message("assistant"):
        ui.show_answer(answer)
if question := st.chat_input("Ask about a stock, a market or your portfolio", max_chars=500):
    st.chat_message("user").markdown(ui.text(question))
    with st.chat_message("assistant"):
        with st.spinner("Leo is reading the evidence…"):
            answer = leo.ask(question)
        ui.show_answer(answer)
    chat.append(answer)
