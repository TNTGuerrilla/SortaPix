"""Face analysis loads only the models the pipeline uses and still yields embeddings."""
import pytest


@pytest.mark.slow
def test_face_app_loads_only_the_modules_we_use(categorize):
    """The pipeline reads bbox, det_score, and normed_embedding only, so the
    landmark and genderage models are pure cost."""
    assert set(categorize.get_face_app().models) == {"detection", "recognition"}


@pytest.mark.slow
def test_faces_still_carry_recognition_embeddings(categorize, sample_images):
    """Loading fewer modules must not remove the embedding identify_face matches against."""
    for name, image in sample_images.items():
        faces = categorize.get_face_app().get(image)
        if not faces:
            continue
        for face in faces:
            assert face.normed_embedding is not None, f"{name}: embedding missing"
            assert face.normed_embedding.shape == (512,), f"{name}: wrong embedding shape"
        return
    pytest.fail("no sample image produced a face, cannot verify embeddings")
