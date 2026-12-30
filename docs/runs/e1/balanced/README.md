# Sharing a parent across four review orders

On one dedicated m7i.xlarge running Virtax 0.1.21, sharing a prepared parent took **145.854 seconds** across four blocks. Separate reviews took **210.750 seconds**. The shared workflow used **30.8% less elapsed time** and **33.4% less aggregate host CPU**. Each workflow used 16 clean grading VMs.

**Evidence available here** includes [aggregate measurements and recording digests](summary.json). The collector and a separate replay process on the same lab host verified the original journals. The journals and raw host samples remain private. Run `python3 scripts/e1_balanced_summary.py` to check the arithmetic. The public summary alone cannot establish the timing samples, grades or execution history. The [earlier two-block pilot](../matched/) includes independently replayable journals.

## What changing the order showed

The earlier pilot changed both orders together. Blocks 3 and 4 below add the missing combinations. Each block used the same clean grade order in both workflows.

| Block | First workflow | Graded first | Separate | Shared | Time saved |
| --- | --- | --- | ---: | ---: | ---: |
| 1 | Separate | Mask | 52.960 s | 35.960 s | 17.001 s |
| 2 | Shared | Repair | 52.695 s | 36.060 s | 16.636 s |
| 3 | Separate | Repair | 51.639 s | 37.568 s | 14.071 s |
| 4 | Shared | Mask | 53.455 s | 36.267 s | 17.188 s |

The shared workflow finished first in all four comparisons. Its branches still executed the repair before the mask. The eight measured arms completed in one attempt with one block per combination. This fixed schedule cannot establish the size of an ordering effect, a latency distribution, cross-host performance or dollar savings.

## Where the time went

| Phase across all four blocks | Separate | Shared |
| --- | ---: | ---: |
| Parent preparation through capture | 70.500 s | 35.060 s |
| Remaining fork, inspection and cleanup | 60.370 s | 31.046 s |
| Clean grading and teardown | 77.812 s | 78.543 s |
| Outside driver windows | 2.068 s | 1.204 s |

Clean grading took 0.731 seconds longer in the shared workflow. The savings came mainly from preparing fewer parents and repeating fewer inspection and cleanup steps. Separate reviews inspected the original child alongside each candidate. The shared workflow checked the original on its parent and inspected both candidates. Host CPU overlapped all phases and totaled 160.01 versus 106.54 seconds.

The [collector](https://github.com/connex123/Tomograph/commit/028485dcf74c4b3df9893b527e94bfcea3063abb) used the [four-block schedule](../../../implementation/performance.md#balanced-matched-pilot) and the same driver and scanner hashes as the earlier matched pilot. Replay checked 28 journals covering 1,840 events, 688 operations and 104 VM launches. All 32 clean grades reproduced the expected scores of 6/8 for the original, 7/8 for the exception mask and 8/8 for the repair. Final inventory showed no machines, Points or disks.

## Verification levels

Anyone with Python 3.10 or newer can run `python3 -I -S -B scripts/e1_balanced_summary.py` from the repository root. The script checks the published file digest, experiment metadata, counts and measurement types before recalculating the totals. It uses only the Python standard library.

An operator who holds the private recording can compare the public numbers with the sample series and journal histories in place. Set `EVIDENCE` to the directory containing the frozen plan, start record, eight intents and eight arm files.

```sh
python3 -I -S -B scripts/independent_review.py "$EVIDENCE" \
  --pin 22141659506f68a7ace399b28f6aca74e33f993346bb091845d3854f6870db5e \
  --summary docs/runs/e1/balanced/summary.json
```

### In-place replay result

The [standalone verifier at dc91af7](https://github.com/connex123/Tomograph/blob/dc91af7ef4191e428628f43508f3498c84668d88/scripts/independent_review.py) passed the command above on the original lab host after the host restarted. The operator checked the downloaded verifier and summary against their SHA-256 digests first. The verifier checked both recording and plan digests and matched every published workflow measurement and count. The remote command returned status only. The underlying journals stayed on the lab disk.

This provides a second implementation of the calculations on the same evidence. An independent operator still needs a separate compatible host to establish reproducibility of a fresh run. For a public example using the same verifier with downloadable journals, see the [two-block recording](../matched/#independent-python-check).
