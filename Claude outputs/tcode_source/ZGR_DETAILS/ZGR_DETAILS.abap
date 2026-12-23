***********************************************************************
* Program : ZGR_DETAILS
* RICEF ID :
* Project : UPS
* Request :
* Creation Date :
* Author :
* Amendment Log:
*|==========|===============   |==========|======================================================|
*|Date:     |Programmer        |TR        |Description                                           |
*|==========|===============   |==========|======================================================|
* 27-11-2020|Chandan Pradhan   |UPDK911308|Delivery Date Addition swrt nishant verma|
* 21-01-2021|Chandan Pradhan   |UPDK911448|DIPL: MATERIAL SUB GROUP : CHANDAN PRADHAN :21-01-2021|
* 10-08-2021|Raghavesh Tripathi|UPDK912077|DIPL : DOC TYPE ADDITION RAGHAVESH 10082021|
* 20-08-2021|Raghavesh Tripathi|UPDK912112|DIPL:MM:GR DETAILS FIELD ADD RAGHAVESH 20082021       |
*|----------|---------------|----------|---------------------------------|




REPORT  zgr_report NO STANDARD PAGE HEADING.

*>>>> Global Data declaration
INCLUDE zgr_report_top.
*>>>> Selection screen declaration
INCLUDE zgr_report_sel.
*>>>> Subroutine pool
INCLUDE zgr_report_form.

AT SELECTION-SCREEN.
  PERFORM validation.

START-OF-SELECTION.
  PERFORM get_data.
  PERFORM process_data.
  PERFORM display_data.

INCLUDE zgr_details_status_1001o01.