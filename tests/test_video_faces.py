"""Faces in a video are grouped before anyone is named, so one person seen in
many frames is one person, and a face too small to recognise is nobody."""
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from analyzer import faces, video_faces
from analyzer.identities import IdentityRegistry
from analyzer.video_faces import VideoFaces


def direction(*weights):
    """A unit embedding with the given leading values."""
    vector = np.zeros(faces.EMBEDDING_DIM, dtype=np.float32)
    vector[:len(weights)] = weights
    return vector / np.linalg.norm(vector)


ALICE, BOB = direction(1), direction(0, 1)


def make_face(size=100, score=0.9, nose=50, left=0):
    """A square face. The eyes are 40 apart around x=50, so nose=50 faces the
    camera and nose=80 is a profile."""
    landmarks = [30, 40, 70, 40, nose, 60, 35, 80, 65, 80]
    return faces.Face(box=np.array([left, 0, left + size, size]), score=score,
                      row=np.array([left, 0, size, size, *landmarks, score], dtype=np.float32))


def collect(*sightings, **options):
    """Groups from (second, embedding) or (second, embedding, face)."""
    found = VideoFaces(**options)
    for second, embedding, *face in sightings:
        found.add(second, face[0] if face else make_face(), embedding, np.zeros((100, 100, 3), np.uint8))
    return found.groups()


def test_one_person_across_frames_is_one_group():
    [group] = collect((0, ALICE), (5, direction(1, 0.3)), (10, direction(1, 0, 0.3)))
    assert group.seconds == {0, 5, 10}


def test_different_people_are_separate_groups():
    assert len(collect((0, ALICE), (5, BOB))) == 2


def test_two_faces_in_one_frame_are_never_one_person():
    """Even identical ones: nobody is in a frame twice."""
    assert len(collect((0, ALICE), (0, ALICE))) == 2


def test_groups_sharing_a_frame_stay_apart_when_a_later_face_fits_both():
    groups = collect((0, ALICE), (0, direction(1, 0.2)), (5, direction(1, 0.1)))
    assert sorted(len(group.seconds) for group in groups) == [1, 2]


def test_a_group_joins_on_its_average_not_on_one_lucky_face():
    """The last face is 0.5 similar to one of the two but 0.25 on average."""
    group_a = direction(1, 0, 0)
    group_b = direction(0.8, 0.6, 0)
    odd = direction(0, 0.8333, 0.5528)
    assert float(group_b @ odd) == pytest.approx(0.5, abs=0.01)
    assert len(collect((0, group_a), (5, group_b), (10, odd))) == 2


def test_the_most_seen_person_comes_first():
    groups = collect((0, BOB), (0, ALICE), (5, ALICE))
    assert [len(group.seconds) for group in groups] == [2, 1]


@pytest.mark.parametrize("better, worse", [
    (make_face(size=140), make_face(size=90)),
    (make_face(score=0.95), make_face(score=0.8)),
    (make_face(nose=50), make_face(size=140, nose=80)),
], ids=["larger", "surer", "facing the camera"])
def test_the_clearest_face_stands_for_the_group(better, worse):
    for sightings in ([(0, ALICE, better), (5, ALICE, worse)], [(0, ALICE, worse), (5, ALICE, better)]):
        [group] = collect(*sightings)
        assert group.best.face is better


def test_a_long_video_is_grouped_as_it_goes():
    """Only one crop per group is kept, so memory does not grow with length."""
    found = VideoFaces(group_every=10)
    for second in range(200):
        found.add(second, make_face(), ALICE if second % 2 else BOB, np.zeros((100, 100, 3), np.uint8))
        assert len(found) <= 12
    assert [len(group.seconds) for group in found.groups()] == [100, 100]


def test_a_crop_does_not_keep_its_whole_frame_in_memory():
    frame = np.zeros((1000, 1000, 3), np.uint8)
    found = VideoFaces()
    found.add(0, make_face(), ALICE, frame[:100, :100])
    assert not np.shares_memory(found.groups()[0].best.crop, frame)


def test_a_video_with_no_faces_has_no_groups():
    assert VideoFaces().groups() == []


# The rest run analyze_video itself, with only the face models replaced.

@pytest.fixture
def people(categorize, monkeypatch):
    """A private registry, and the people saved to disk during the test."""
    registry, saved = IdentityRegistry(), {}
    monkeypatch.setattr(categorize, "identity_registry", registry)
    monkeypatch.setattr(categorize, "taken_person_indices", set())
    monkeypatch.setattr(categorize, "save_identity",
                        lambda label, crop, embedding=None, source=None: saved.update({label: embedding}))
    return SimpleNamespace(registry=registry, saved=saved)


@pytest.fixture
def analyze(categorize, tmp_path, monkeypatch):
    """Analyze a blank video whose sampled frames hold the given faces, each
    an (embedding, face) pair."""
    def run(*frames):
        path = tmp_path / "clip.mp4"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 2, (320, 240))
        # 2 frames a second, sampled every 5 seconds. The brightness says which
        # sampled frame it is, since they are looked at in any order.
        for i in range(len(frames) * 10):
            writer.write(np.full((240, 320, 3), 20 + 30 * (i // 10), dtype=np.uint8))
        writer.release()

        sampled = []

        def detect(image):
            number = round((float(image.mean()) - 20) / 30)
            sampled.append(number)
            return [face for _, face in frames[number]]

        embeddings = {id(face): embedding for frame in frames for embedding, face in frame}
        monkeypatch.setattr(categorize, "get_faces", lambda: SimpleNamespace(
            detect=detect,
            embed=lambda image, face: embeddings[id(face)]))
        metadata = categorize.analyze_video(str(path))
        assert sorted(sampled) == list(range(len(frames))), "not every frame was sampled"
        return metadata["faces"]
    return run


@pytest.mark.slow
def test_a_stranger_in_two_frames_becomes_one_person(people, analyze):
    clear, small = make_face(size=140, score=0.8), make_face(size=90, score=0.85)
    found = analyze([(direction(1, 0.3), small)], [(ALICE, clear)])

    assert found == [{"label": "Person 1", "box": [0, 0, 140, 140], "confidence": pytest.approx(0.8)}]
    assert people.saved.keys() == {"Person 1"}
    assert people.registry.best_match(ALICE, 0.99)[0] == "Person 1", "not known by the clearest face"


@pytest.mark.slow
def test_a_stranger_in_one_frame_is_not_a_person(people, analyze):
    assert analyze([(ALICE, make_face())], []) == []
    assert people.registry.count() == 0 and not people.saved


@pytest.mark.slow
def test_a_stranger_in_a_clip_sampled_once_becomes_a_person(people, analyze):
    """A clip under 6 seconds has a single sampled frame to be seen in."""
    assert [face["label"] for face in analyze([(ALICE, make_face())])] == ["Person 1"]
    assert people.saved.keys() == {"Person 1"}


@pytest.mark.slow
def test_a_known_person_in_one_frame_is_recognised(people, analyze):
    people.registry.add("Alice", ALICE)
    assert [face["label"] for face in analyze([(ALICE, make_face())], [])] == ["Alice"]


@pytest.mark.slow
def test_small_faces_are_ignored_even_when_they_match(people, analyze):
    people.registry.add("Alice", ALICE)
    size = video_faces.MIN_FACE_PX - 1
    assert analyze([(ALICE, make_face(size))], [(ALICE, make_face(size))]) == []


@pytest.mark.slow
def test_two_people_in_one_frame_are_not_given_one_name(people, analyze):
    """The second is as close to Alice as the first, but she is already there."""
    people.registry.add("Alice", ALICE)
    twin = direction(1, 0.2)
    found = analyze([(ALICE, make_face()), (twin, make_face(left=150))],
                    [(ALICE, make_face()), (twin, make_face(left=150))],
                    [(ALICE, make_face())])
    assert sorted(face["label"] for face in found) == ["Alice", "Person 1"]


@pytest.mark.slow
def test_a_person_split_into_two_groups_is_listed_once(people, analyze):
    """Two looks too different to group, both known to be Alice."""
    people.registry.extend("Alice", [ALICE, BOB])
    found = analyze([(ALICE, make_face(score=0.8))], [(BOB, make_face(score=0.9))])
    assert [(face["label"], face["confidence"]) for face in found] == [("Alice", pytest.approx(0.9))]
