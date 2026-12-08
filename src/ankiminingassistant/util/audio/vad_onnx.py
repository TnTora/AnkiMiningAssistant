from typing import TYPE_CHECKING

import numpy as np
import numpy.typing as npt
import onnxruntime
import soxr

if TYPE_CHECKING:
    from os import PathLike


def resample(x: npt.NDArray, old_sr: int, new_sr: int) -> npt.NDArray:
    return soxr.resample(x, old_sr, new_sr)


class ONNX_Vad:

    def __init__(self, path: "str | bytes | PathLike"):
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1

        if "CPUExecutionProvider" in onnxruntime.get_available_providers():
            self.session = onnxruntime.InferenceSession(path, providers=["CPUExecutionProvider"], sess_options=opts)
        else:
            self.session = onnxruntime.InferenceSession(path, sess_options=opts)

        self.sr_to_num_samples = {8000: 256, 16000: 512}
        self.reset()

    def reset(self):
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros(0)
        self._last_sr = 0


    def _prepare_input(self, block: npt.NDArray, sr: int) -> tuple[npt.NDArray, int]:
        if block.ndim > 2:  # noqa: PLR2004
            msg = f"Wrong audio chunk ndim: {block.ndim} > 2"
            raise ValueError(msg)

        target_sr = 16000
        if sr not in self.sr_to_num_samples:
            if sr < 16000:  # noqa: PLR2004
                target_sr = 8000
            block = resample(block, sr, target_sr)

        if block.ndim == 2:  # noqa: PLR2004
            if block.shape[0] > block.shape[1]:
                block = block.T
            if block.shape[0] > 1:
                block = np.mean(block, axis=0)

        if block.ndim == 1:
            block = block.reshape((1, -1))

        return block, target_sr

    def __call__(self, block: npt.NDArray, sr: int) -> float:
        if (block.dtype != np.float32):
            block = np.astype(block, np.float32)

        block, target_sr = self._prepare_input(block, sr)

        if (self._last_sr) and (self._last_sr != target_sr):
            self.reset()

        context_size = 64 if target_sr == 16000 else 32  # noqa: PLR2004

        if not len(self._context):
            self._context = np.zeros((1, context_size), dtype=np.float32)

        block = np.concatenate((self._context, block), axis=1)
        ort_inputs = {"input": block, "state": self._state, "sr": np.array(target_sr, dtype="int64")}
        ort_outs = self.session.run(None, ort_inputs)
        out, state = ort_outs
        self._state = state

        self._context = block[..., -context_size:]
        self._last_sr = target_sr

        return out.item()  # ty: ignore[missing-union-attribute]
