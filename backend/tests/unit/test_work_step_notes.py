"""HRP-1326: the step panel shows a step's note. Nothing in the backend
changed for it - this pins what the panel relies on: a note written through
the API comes back, as written, with the step list the process page loads."""

from __future__ import annotations


async def test_a_note_written_through_the_api_comes_with_the_steps(auth_client):
    url = "/api/work/containers"
    created = await auth_client.post(
        url, json={"type": "process", "title": "Payroll", "description": "Pay"}
    )
    cid = created.json()["id"]
    step = await auth_client.post(
        f"{url}/{cid}/steps",
        json={"title": "Collect the hours", "notes": "Anna does it by hand."},
    )
    assert step.status_code == 201, step.text
    assert step.json()["notes"] == "Anna does it by hand."
    bare = await auth_client.post(f"{url}/{cid}/steps", json={"title": "Pay out"})
    assert bare.json()["notes"] is None

    note = "Today Anna does it by hand.\nA script takes it over next quarter."
    patched = await auth_client.patch(
        f"/api/work/steps/{step.json()['id']}", json={"notes": note}
    )
    assert patched.status_code == 200, patched.text
    listed = await auth_client.get(f"{url}/{cid}/steps")
    assert [s["notes"] for s in listed.json()] == [note, None]
