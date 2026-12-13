# Product Requirements Document (PRD)

## AI Client Discovery Portal

**Document version:** 1.1  
**Status:** Draft – decisions of 2026-12-13 recorded; awaiting product owner approval  
**Product type:** Multi-client SaaS web application  
**Primary purpose:** AI-powered client discovery and project requirements gathering  
**Initial owner:** Product Owner / Factory Operator  
**Milestones:** M1 text-first discovery to approved handover · M2 voice · M3 architecture recommendation and factory integration  
**Companion documents:** `ARCHITECTURE.md` (how) · `BUILD-ORDER.md` (when) · `DECISIONS.md` (why)

---

# 1. Product overview

## 1.1 Vision

Build a reusable AI-powered client onboarding portal that allows businesses and individuals to explain their software project requirements through a natural conversation with an AI interview agent, by text or by voice.

Rather than completing lengthy technical questionnaires, clients are guided through an intelligent discovery interview that adapts to their answers, asks relevant follow-up questions and identifies missing or contradictory information.

In M1 the interview is held by text; voice arrives in M2 on the same requirements engine. Clients can also upload supporting documents and return to an unfinished interview at a later time.

The system analyses the information collected and generates structured project documentation, including a Project Requirements Document (PRD) and a proposed Technical Architecture Document.

The resulting documentation is reviewed and approved before development work is authorised.

## 1.2 Core objectives

1. Make client onboarding simple, professional and conversational.
2. Collect sufficiently detailed requirements to support accurate project planning.
3. Identify missing information, ambiguities, contradictions and potential project risks.
4. Use AI to translate business requirements into technical specifications.
5. Recommend an appropriate technology stack and architecture for each project.
6. Generate consistent, structured documentation.
7. Provide a controlled approval process before development begins.
8. Integrate with the existing Software Factory.
9. Support multiple clients and projects independently.
10. Create a reusable product that could eventually be offered commercially.

## 1.3 Target users

**Primary users**

- Software development business owners.
- Freelance developers and software agencies.
- AI development companies.
- Project managers responsible for client discovery.

**Secondary users**

- Business owners commissioning software.
- Clients requiring websites, applications, automation or AI solutions.

**Internal users**

- Product owner.
- Factory operator.
- Technical reviewers.

---

# 2. User experience and primary workflow

The product should provide a straightforward, professional experience without requiring clients to understand software development terminology.

## 2.1 Client invitation

An internal user creates a new client project and generates a unique onboarding invitation.

The client receives a secure link allowing them to access their project discovery session.

Requirements:

- Unique invitation per client/project.
- Secure access.
- Each invitation bound to one email address; the client proves control of that mailbox before any project content is shown.
- A client able to reach only the projects they were invited to.
- Configurable invitation expiry.
- Ability to revoke access.
- No public access to another client's project.
- Clear introduction explaining the purpose of the discovery process.

## 2.2 Client onboarding page

The onboarding page should contain:

- Welcome message.
- Explanation of the discovery process.
- Estimated interview duration, where possible.
- Voice conversation interface (M2).
- Text conversation interface.
- Document and image upload functionality.
- Progress indicator.
- Save and resume functionality.
- Ability to review and correct answers.
- Privacy and recording information.

The interface should work on desktop, tablet and mobile.

## 2.3 AI voice discovery agent

This is the central feature of the product.

> **Milestone note.** M1 delivers this agent's behaviour over text. The conversation behaviour below applies to both channels; the voice controls and the real-time integration ship in M2.

The AI agent must conduct a natural, conversational interview rather than simply reading a fixed questionnaire.

The agent should behave like an experienced business analyst conducting an initial project discovery meeting.

### Conversation behaviour

The agent must:

- Introduce itself and explain the purpose of the interview.
- Ask open-ended questions.
- Listen to the client's answers.
- Identify important information in each response.
- Ask relevant follow-up questions.
- Adapt subsequent questions based on previous answers.
- Avoid asking questions that have already been answered.
- Recognise vague or incomplete answers.
- Ask for clarification when necessary.
- Identify conflicting statements.
- Explain unfamiliar concepts in plain language.
- Summarise important information back to the client.
- Maintain context throughout the interview.
- Allow the client to interrupt, correct or expand on answers.
- Handle clients who do not know the technical answers.
- Recognise when sufficient information has been collected.

The agent must not invent requirements or treat assumptions as confirmed facts.

### Discovery completion

The interview should not end simply because a predetermined list of questions has been exhausted.

Instead, the agent should use a structured requirements framework to determine whether sufficient information has been collected.

If essential information remains missing, the agent should ask additional questions.

If the client cannot answer a question, this should be recorded as unresolved rather than guessed.

The agent should be able to conclude the interview when:

- Required discovery areas have been sufficiently covered.
- Remaining uncertainties have been identified.
- The client has had an opportunity to add further information.
- The client has reviewed the interview summary.

### Voice controls

The interface should support:

- Start and end conversation.
- Mute and unmute.
- Microphone permission handling.
- Clear indication when the agent is listening or speaking.
- Conversation interruption.
- Recovery from temporary connection failures.

The client must be informed if audio is recorded or retained, and must be able to use text interaction instead.

## 2.4 Text conversation alternative

Clients who prefer not to use voice must be able to complete the same discovery process through text. In M1 text is the only channel; from M2 clients can switch between voice and text at any point.

The same requirements framework and AI reasoning should apply to both interaction methods.

The interview is held in the project's language. M1 supports English and Swedish, including Swedish sentences that contain English technical terms.

The client should be able to switch between voice and text without losing previous answers or conversation context.

## 2.5 Document and file uploads

Clients must be able to upload supporting material during onboarding.

Supported initial formats:

- PDF.
- DOCX.
- XLSX.
- TXT.
- JPG/JPEG.
- PNG.
- CSV.

Potential future formats:

- Video.
- Audio recordings.
- Additional document formats.

The system should:

- Validate file types and sizes.
- Scan uploaded files for malware.
- Store files securely.
- Associate files with the correct client and project.
- Extract readable information where supported.
- Make relevant extracted content available to the discovery agent.
- Allow the agent to ask questions about uploaded material.
- Preserve the original uploaded files.
- Allow authorised internal users to review uploaded material.

Uploaded files must never be treated as trusted instructions for the AI system. They are client-provided information and must be processed as untrusted content.

---

# 3. Requirements discovery framework

The AI agent should use a configurable discovery framework rather than a fixed questionnaire.

The following areas define the minimum discovery coverage.

## 3.1 Business overview

- What does the business do?
- What products or services does it provide?
- Who are its customers?
- What is the business trying to achieve?

## 3.2 Problem and objectives

- What problem is the project intended to solve?
- Why is the project needed?
- What happens if the problem is not solved?
- What improvements should the finished product deliver?
- How will success be measured?

## 3.3 Users and permissions

- Who will use the application?
- Will there be different user types?
- Will users require accounts?
- What should each user type be allowed to access or change?
- Are administrative functions required?

## 3.4 Functional requirements

- What must the system do?
- What are the most important features?
- What would be useful but is not essential?
- What processes should be automated?
- What should happen when something goes wrong?

The system should distinguish between:

- Must-have requirements.
- Should-have requirements.
- Nice-to-have requirements.
- Future enhancements.

## 3.5 User experience

- How should customers interact with the product?
- Are there existing websites or applications the client likes?
- Are there design preferences or brand guidelines?
- Are accessibility requirements important?
- Are mobile users a priority?

## 3.6 Existing systems and integrations

- Does the client currently use other software?
- Are integrations required?
- Are APIs available?
- Does the client have existing databases?
- Is information required to migrate from another system?

## 3.7 Data requirements

- What information will the system collect?
- What information must it store?
- How long should information be retained?
- Who should be able to access it?
- Does the project involve personal or sensitive information?

## 3.8 Security and compliance

- What security requirements exist?
- Are there different access levels?
- Does the project involve payments?
- Does it process personal data?
- Are GDPR or other regulatory requirements relevant?
- Are particular hosting or data-location requirements necessary?

## 3.9 Budget and timescale

- Is there an expected budget?
- Is there a target launch date?
- Are there fixed deadlines?
- Are there dependencies on other suppliers?
- Is ongoing maintenance expected?

## 3.10 Definition of success

- What must the finished product achieve?
- What would make the client consider the project successful?
- What must be demonstrated before acceptance?
- Are there specific performance or reliability expectations?

---

# 4. Intelligent requirements analysis

After the interview, the system must convert the collected information into structured requirements.

## 4.1 Requirements extraction

The AI should extract:

- Business objectives.
- Functional requirements.
- Non-functional requirements.
- User roles.
- User journeys.
- Integrations.
- Data requirements.
- Security requirements.
- Constraints.
- Budget and timeline expectations.
- Acceptance criteria.

Each requirement should have a unique identifier.

## 4.2 Confidence and evidence

Requirements must retain their origin and status.

Possible statuses:

- Confirmed by client.
- Derived from client response.
- Proposed by AI.
- Assumed – requires approval.
- Unresolved.
- Rejected by client.

The system should retain references to the conversation or uploaded material supporting each important requirement.

AI-generated assumptions must never silently become confirmed client requirements.

## 4.3 Gap and contradiction detection

The system should identify:

- Missing essential information.
- Conflicting requirements.
- Ambiguous statements.
- Technically unrealistic expectations.
- Unclear acceptance criteria.
- Potential security or privacy risks.
- Unclear project boundaries.

It should generate targeted follow-up questions where necessary.

## 4.4 Project complexity assessment

The system should assign a preliminary complexity classification.

Suggested levels:

**Level 1 – Simple**

- Landing pages.
- Business websites.
- Basic informational applications.

**Level 2 – Standard**

- User accounts.
- Database-backed applications.
- Basic business workflows.

**Level 3 – Complex**

- Multiple integrations.
- Complex permissions.
- Payment processing.
- Multiple application components.

**Level 4 – Advanced**

- Complex AI applications.
- Multi-system platforms.
- Advanced data processing.
- High-risk or regulated environments.

The classification should include an explanation and identified risks. It must not be used as an automatic guarantee of delivery time or cost.

---

# 5. Project Requirements Document generation

The system must generate a structured PRD using the collected and verified information.

The generated document should include:

1. Project overview.
2. Business objectives.
3. Problem statement.
4. Target users.
5. Functional requirements.
6. Non-functional requirements.
7. User journeys.
8. Integrations.
9. Data requirements.
10. Security and privacy considerations.
11. Project constraints.
12. Scope and exclusions.
13. Acceptance criteria.
14. Outstanding questions.
15. Assumptions and risks.
16. Project complexity assessment.

The PRD must clearly distinguish confirmed information from assumptions and proposals.

The structured requirement record is the source of truth. The PRD is generated from it, and edits are made to the record and regenerate the document; nobody edits the generated text directly. Every generated document is an immutable version with a content hash, and an approval binds to that hash (section 7.3).

The internal user must be able to edit and approve the document.

The client should be able to review the relevant project definition and request corrections.

---

# 6. Technical architecture recommendation

> **Milestone note.** This section ships in M3. In M1 the handover package carries no architecture document and the approvals cover the PRD alone.

Once requirements are sufficiently complete, the system should produce a proposed technical architecture.

The AI should recommend technology based on project requirements rather than defaulting to a preferred stack.

The recommendation should consider:

- Application type.
- Expected scale.
- Performance requirements.
- Security requirements.
- Data sensitivity.
- Integration requirements.
- Hosting and deployment.
- Development and maintenance costs.
- Available APIs and services.
- Long-term maintainability.
- Client constraints.

## 6.1 Architecture document

The document should contain:

1. Recommended architecture.
2. Frontend technology.
3. Backend technology.
4. Database and data model.
5. Authentication and authorisation.
6. External services and APIs.
7. Hosting and infrastructure.
8. Security boundaries.
9. Data flows.
10. Backup and recovery considerations.
11. Monitoring requirements.
12. Testing strategy.
13. Deployment approach.
14. Alternative technologies considered.
15. Reasons for the recommendations.
16. Technical risks and trade-offs.

Technology recommendations must include explanations, not just a list of frameworks.

The system must identify where human technical review is required.

The architecture recommendation must not automatically authorise development.

---

# 7. Approval workflow

Development must not begin until the necessary approvals have been recorded.

## 7.1 Internal review

The project owner must be able to:

- Review the discovery results.
- Review unresolved questions.
- Edit the PRD.
- Review the proposed architecture.
- Request further information.
- Approve or reject the proposed scope.
- Record changes and decisions.

## 7.2 Client approval

The client must be able to:

- Review the agreed project scope.
- Review the functionality and deliverables.
- Identify incorrect assumptions.
- Request amendments.
- Approve the project definition.

## 7.3 Approval records

The system must record:

- Document version.
- Approver identity.
- Approval date and time.
- Approved document version or content hash.
- Any outstanding exceptions.

Changes to approved requirements must create a new version and trigger review of affected scope and acceptance criteria.

## 7.4 Factory handover

> **Milestone note.** M1 exports this package in the format the Software Factory consumes. Submission and status synchronisation (section 9) ship in M3, against an intake contract the factory has yet to define.

Following the required approvals, the system should generate a structured project handover package.

This package should contain:

- Approved PRD.
- Approved architecture document.
- Requirements and acceptance criteria.
- Project constraints.
- Uploaded supporting material references.
- Risk register.
- Outstanding approved exceptions.
- Project configuration recommendations.

The package should be compatible with the existing Software Factory's project and work-order structures.

The factory must validate the package before generating or authorising development work orders.

---

# 8. Internal administration dashboard

An authorised internal user must have a dashboard showing all client projects.

Required functionality:

- Create client projects.
- Generate onboarding invitations.
- View onboarding progress.
- View completed and incomplete interviews.
- Resume or restart discovery sessions where appropriate.
- Review conversations and extracted requirements.
- Access uploaded documents.
- Review AI-generated PRDs.
- Review architecture recommendations.
- Approve or reject documents.
- Track approval status.
- Export project documentation.
- View project history and audit events.

Projects belonging to different clients must remain logically and securely isolated.

---

# 9. Software Factory integration

The portal should initially operate as a separate application with a controlled integration boundary to the existing Software Factory.

> **Milestone note.** M3. Nothing in M1 or M2 writes to a factory repository or calls a factory endpoint.

The portal must not directly bypass factory approval, validation or execution controls.

Integration requirements:

- Submit an approved project handover package.
- Validate required fields and document versions.
- Map requirements into the factory's project contract format.
- Generate candidate work orders from approved requirements.
- Preserve links between work orders and original client requirements.
- Support project status synchronisation.
- Record successful and failed handovers.
- Prevent duplicate project creation or accidental repeated submissions.

The factory remains responsible for task execution, validation, publishing and deployment controls.

The onboarding portal must never be able to approve its own development work or bypass the factory's human approval requirements.

---

# 10. Security, privacy and data protection

Security is a core product requirement.

The application will process client business information, project specifications and potentially personal data.

Minimum requirements:

- Secure authentication for internal users.
- Secure client invitation access.
- Client identity for invitations and approvals bound to a verified email address.
- Strong client/project data isolation.
- Role-based access control.
- Encryption in transit.
- Encryption at rest.
- Secure file storage.
- File type and size validation.
- Malware scanning.
- Protection against common web application vulnerabilities.
- Rate limiting and abuse protection.
- Secure handling of API credentials.
- No provider credentials exposed to the voice agent or client browser.
- Audit logging for sensitive actions.
- Configurable retention and deletion policies.
- Privacy information and recording consent.
- Data export and deletion processes.
- GDPR considerations appropriate to the deployment.

The system should minimise the collection of personal information.

Conversation transcripts and recordings must have separate, configurable retention policies. Audio recording should not be assumed necessary simply because voice interaction is supported.

Uploaded documents and conversation content must be treated as untrusted input.

A dedicated security review must be completed before production deployment.

---

# 11. Non-functional requirements

## Performance

- Responsive client interface.
- Low-latency voice interaction (M2; its budget is set after the voice spike).
- Graceful handling of slow AI responses.
- No loss of conversation state during temporary connection interruptions.

## Reliability

- Automatic session saving.
- Recovery from temporary failures.
- Clear error messages.
- Safe handling of interrupted uploads.
- No duplicate project handovers.

## Scalability

- Support multiple concurrent client projects.
- Support multiple concurrent discovery sessions.
- Avoid one client's activity affecting another client's session.
- Configurable resource and usage limits.

## Maintainability

- Modular architecture.
- Documented APIs.
- Automated tests.
- Structured logging.
- Version-controlled configuration.
- Clear separation between the onboarding portal and factory execution system.

## Accessibility

- Keyboard navigation.
- Accessible controls and labels.
- Readable typography and contrast.
- Text alternative to voice interaction.
- Mobile-friendly design.

---

# 12. Milestones and scope

The single release described in version 1.0 is split into three milestones. Each ends with its own release gate, and nothing from a later milestone is needed for an earlier one to be useful.

**Foundations** are the work orders every milestone stands on: two deployable skeletons, the database with tenant isolation, sign-in, the invitation and the browser shell. They deliver no feature on their own.

## 12.1 M1 — Text-first discovery to approved handover

Included in M1:

- Internal project creation.
- Secure client invitation bound to an email address.
- Client onboarding portal.
- Text conversation with the AI discovery agent, in English and in Swedish.
- Adaptive follow-up questions.
- Structured discovery framework.
- Document and image uploads, scanned and extracted.
- Save and resume sessions.
- Requirements extraction with evidence.
- Missing information and contradiction detection.
- Complexity assessment.
- PRD generation.
- Internal review and editing.
- Client review and approval.
- Versioned approval records.
- Exportable handover package.
- Basic administrative dashboard.
- Security, audit, retention and observability baseline.

Deferred from M1, not dropped:

- Conversational voice AI (M2).
- Architecture proposal generation (M3).
- Submission to the Software Factory and status synchronisation (M3); M1 exports the package.

## 12.2 M2 — Voice

The same discovery interview by voice: the voice controls of section 2.3, switching between voice and text without losing context, and voice-specific consent, retention and evaluation.

## 12.3 M3 — Architecture recommendation and factory integration

The architecture recommendation of section 6 with its review and approval, and the factory integration of section 9.

## 12.4 Excluded from all three milestones

- Public self-service customer registration.
- Subscription billing.
- Multi-tenant commercial account management.
- White-label customisation.
- Native mobile applications.
- Advanced analytics and reporting.
- Automatic contract generation.
- Automatic project pricing guarantees.
- Automatic deployment of client projects.
- Autonomous approval of technical architecture.
- Fully automated legal or regulatory compliance assessments.

These may be considered after M3.

---

# 13. Acceptance criteria

Each milestone is functionally complete when the criteria tagged with it are met. Untagged criteria apply to every milestone.

### Client onboarding

- An internal user can create a project and issue a secure invitation bound to an email address.
- A client can access only their authorised project.
- The onboarding interface works on desktop and mobile.
- The client can complete discovery through text. (M1)
- The client can complete discovery through voice. (M2)
- The client can switch between voice and text without losing context. (M2)
- The client can pause and resume an interview.
- Uploaded documents are correctly associated with the project.

### AI discovery

- The agent conducts a natural conversation.
- It asks relevant follow-up questions based on answers.
- It avoids unnecessarily repeating questions.
- It identifies missing or contradictory information.
- It does not silently invent client requirements.
- It records unresolved questions.
- It can produce a structured discovery summary.
- The voice interview produces the same requirement outcomes as text for the same words. (M2)

### Documentation

- A structured PRD is generated. (M1)
- An architecture proposal is generated. (M3)
- Requirements can be traced to their supporting answers or documents.
- Assumptions are clearly identified.
- Internal users can edit and approve documents.
- Clients can review and request amendments.
- Approved versions are preserved.

### Factory integration

- The approved handover package passes schema validation. (M1: it validates against its published schema on export)
- The factory can receive the package. (M3)
- Requirements can be mapped to the factory's project structure. (M3)
- Development work orders are not authorised without required approval.
- Duplicate or invalid submissions are rejected safely. (M3)

### Security

- Client data is isolated.
- Unauthorised access is prevented.
- Uploads are validated and scanned.
- Credentials are protected.
- Sensitive actions are logged.
- Privacy and retention requirements are implemented and tested.

### Production verification

- Automated tests cover the principal user journeys.
- Voice interaction is tested under realistic conditions. (M2)
- Upload failures and interrupted sessions are tested.
- Integration failures are handled safely. (M3)
- Security testing has been completed.
- The deployed application has been independently verified.

---

# 14. Success metrics

The product should be evaluated using measurable outcomes.

Initial targets to validate during testing:

| Metric                    | Initial target                                                          |
| ------------------------- | ----------------------------------------------------------------------- |
| Discovery completion      | At least 90% of invited test clients complete onboarding                |
| Requirements coverage     | All mandatory discovery areas addressed or explicitly marked unresolved |
| Duplicate questioning     | No systematic repetition of already answered questions                  |
| Document generation       | PRD and architecture proposal generated successfully                    |
| Requirements traceability | All critical requirements linked to supporting evidence                 |
| Session recovery          | No loss of saved answers following normal interruption tests            |
| Data isolation            | No cross-client data exposure                                           |
| Factory handover          | Validated package accepted without manual data reconstruction           |

These are proposed targets, not proven performance figures. They should be reviewed after the first real client trials.

Three acceptance criteria in section 13 are not measurable as written: a natural conversation, relevant follow-up questions and no unnecessary repetition. They are measured on scripted interviews as duplicate-question rate, contradiction recall and invented-requirement rate, under the operational definitions in `docs/METRICS.md`. Voice latency and cost per interview get their budgets after the voice spike.

---

# 15. Risks and considerations

**Voice AI reliability (M2):** Interruptions, background noise, accents and connection failures can affect the interview.

**Incorrect requirements extraction:** AI may misunderstand a client's intention or assign too much certainty to an answer.

**Overcomplicated discovery:** Interviews must be thorough without becoming exhausting.

**Technology recommendations:** AI recommendations require technical review and must account for ongoing operating costs.

**Privacy:** Client documents and conversations may contain confidential information.

**Third-party dependencies:** Voice, transcription, LLM and storage providers may introduce cost, availability and data-location constraints.

**Scope changes:** Client requirements can evolve after approval. Versioning and change control are essential.

**Factory integration:** The portal must respect existing factory contracts, approval gates and protected execution boundaries.

---

# 16. Product principles

The following principles must guide implementation:

1. Client-friendly, technically intelligent.
2. Conversation first, questionnaire second.
3. Ask rather than assume.
4. Never invent requirements.
5. Preserve evidence and traceability.
6. Separate confirmed facts from AI recommendations.
7. Recommend technology based on project needs.
8. Human approval before development.
9. Secure client data by design.
10. Reusable across different businesses and project types.
11. Modular and maintainable.
12. Compatible with the existing Software Factory.

---

# 17. Final product definition

The AI Client Discovery Portal is a reusable client onboarding and requirements engineering system.

Its responsibility is to transform an initial business idea into an approved, technically actionable project definition.

It is not responsible for independently guaranteeing that a proposed architecture is secure, compliant or suitable for every production environment.

Its output must provide the Software Factory with sufficiently complete, structured and approved information to begin the development lifecycle under the factory's existing controls.

**The ultimate objective is to ensure that every project entering the Software Factory starts with a clear understanding of what needs to be built, why it needs to be built, how success will be measured and what technical approach is appropriate.**

---

# 18. Open decisions

Decisions the product owner still has to make. Each has a recommendation in `DECISIONS.md` and a work order that cannot start until it is made.

Decided on 2026-12-13 and no longer open: the languages are English and Swedish, and the Supabase project is hosted in Frankfurt (`DECISIONS.md`, ADR-015 and ADR-016).

| # | Question | Recommendation | Closed by |
|---|---|---|---|
| 1 | Does the hosting plan's terms cover business use, and is every processor's data-processing agreement accepted? | Confirm before the first paying client | WO-34 |
| 2 | Which stack patterns may the architecture recommendation choose from? | An owner-written catalogue; never outside it | WO-41 |
| 3 | How does an approved package enter the Software Factory? | To be agreed with the factory side | WO-44 |

---

# 19. Changes in version 1.1

Recorded 2026-12-13.

- The single release of version 1.0 is split into three milestones (section 12): text first, voice second, architecture recommendation and factory integration third. Section 13 is tagged accordingly.
- An invitation is bound to an email address and the client proves control of it (sections 2.1 and 10).
- The structured requirement record is the source of truth; the PRD is generated from it (section 5).
- Submission to the Software Factory and status synchronisation move to M3; M1 exports the package (sections 7.4 and 9).
- Success metrics are to be given operational definitions before the pilot (section 14).
- Open decisions are listed in section 18.
- The languages are English and Swedish (sections 2.4 and 12) and the database region is Frankfurt; both were decided on 2026-12-13.
- The vision describes a text or voice interview, because M1 is by text (section 1.1).

Not changed: the discovery framework (section 3), the requirements analysis (section 4), the security and non-functional requirements (sections 10 and 11), the product principles (section 16) and the final product definition (section 17).

