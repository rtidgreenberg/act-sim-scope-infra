# S08 — Missing explicit topic

**Blocking localized to the route in this fixture.** Connext 7.7.0, 2026-12-21.

Five Alpha writes arrived 400 ms apart before Beta was attached. Alpha had an explicit input and output with runtime type discovery. In the coupled control Beta was a required second output of Alpha’s route. Other variants put Beta in a separate route within one session, two sessions or two domain routes.

Alpha alone and all three independent layouts logged five callbacks before Beta. The coupled control had both Alpha matches but zero callbacks until Beta enabled. This explains why putting several required ports on the same route can stall unrelated work. It does not solve sharing one WAN pair across independent routes.

An [initial probe failure](initial-failure.jsonl) exited 139 after logging two disables for the same name. The probe had indexed cleanup by the last enabled output. Using each disabling port’s own name released both handles and all five final services exited zero. This was a harness error, with no RTI defect established.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
