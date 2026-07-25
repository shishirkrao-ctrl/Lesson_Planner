"""Left-hand progress sidebar: step tracker, skeleton stats, start-over button."""
import streamlit as st

from .state import STEP_LABELS, current_step, reset_state


def render_sidebar() -> None:
    with st.sidebar:
        st.markdown(
            """
            <div class="sh-brand">
                <span class="sh-brand-mark">&#9615;</span>
                <div>
                    <div class="sh-brand-name">Lesson Planner</div>
                    <div class="sh-brand-tag">syllabus &rarr; lesson plan</div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        step = current_step()
        rows = []
        for num, label in STEP_LABELS:
            if num < step:
                cls, mark = "done", "&#10003;"
            elif num == step:
                cls, mark = "active", "&#8250;"
            else:
                cls, mark = "pending", "&middot;"
            rows.append(
                f'<div class="sh-step sh-step-{cls}">'
                f'<span class="sh-step-mark">[{mark}]</span>'
                f'<span class="sh-step-label">{label}</span>'
                f"</div>"
            )
        st.markdown(f'<div class="sh-tracker">{"".join(rows)}</div>', unsafe_allow_html=True)

        if st.session_state["skeleton"]:
            n_units = len(st.session_state["skeleton"])
            n_topics = sum(len(v.get("Subtopics", [])) for v in st.session_state["skeleton"].values())
            st.markdown(
                f"""
                <div class="sh-stat-block">
                    <div class="sh-stat"><span class="sh-stat-label">units</span><span class="sh-stat-value">{n_units}</span></div>
                    <div class="sh-stat"><span class="sh-stat-label">topics</span><span class="sh-stat-value">{n_topics}</span></div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        if st.button("\u21ba  start over", key="reset_btn", width="stretch"):
            reset_state()
            st.rerun()
